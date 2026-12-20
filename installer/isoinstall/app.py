"""isoinstall: instalador en terminal (Textual) para las ISOs hechas con isobuilder.

Uso:
  isoinstall                       asistente (instalación real solo en la ISO live y como root)
  isoinstall --dry-run             asistente sin tocar nada: muestra los comandos
  isoinstall --demo                hardware simulado (para probar la interfaz en cualquier equipo)
  isoinstall --config c.json       precarga las respuestas; con --yes instala sin preguntar
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

from textual.app import App, ComposeResult
from .keys import hotkey, underline_initial
from textual.containers import Horizontal, Vertical
from textual.theme import Theme
from textual.widgets import Button, ContentSwitcher, Footer, OptionList, Static
from textual.widgets.option_list import Option
from textual.widgets._toggle_button import ToggleButton

# Casillas y listas de selección: una marca limpia en vez de la «X» por defecto.
ToggleButton.BUTTON_INNER = "✓"

from .backend import geo, hardware
from .backend.catalog import Catalog, load_catalog
from .backend.config import InstallConfig
from .backend import distro
from .backend.desktop import load_profiles
from .backend.drivers import DriverPlan, choose_drivers
from .backend.plan import Plan, build_plan
from .screens.base import StepPanel
from .screens.desktop import DesktopStep
from .screens.disk import DiskStep
from .screens.install import InstallScreen
from .screens.network import NetworkStep
from .screens.region import RegionStep
from .screens.software import SoftwareStep
from .screens.summary import SummaryStep
from .screens.system import SystemStep
from .screens.users import UsersStep
from .screens.welcome import WelcomeStep

PROJECT_FILE = Path("/etc/isoinstall/project.json")
POST_DIR = Path("/etc/isoinstall/post.d")
UI_MARKER = Path("/tmp/isoinstall.ui-started")
STEPS: list[type[StepPanel]] = [WelcomeStep, RegionStep, NetworkStep, DiskStep, SystemStep,
                                DesktopStep, SoftwareStep, UsersStep, SummaryStep]

DEFAULT_THEME = {"primary": "#7aa2f7", "secondary": "#bb9af7", "accent": "#7dcfff",
                 "foreground": "#e6e6e6", "background": "#1a1a1a", "surface": "#242424",
                 "panel": "#2f2f2f", "success": "#9ece6a", "warning": "#e0af68", "error": "#f7768e"}


class IsoInstallApp(App):
    CSS_PATH = "theme.tcss"
    TITLE = "Instalador"
    ENABLE_COMMAND_PALETTE = False   # el «^p palette» del pie solo confunde a quien instala
    # Terminal estrecha (< 100 columnas): sin menú lateral y con menos margen (theme.tcss).
    HORIZONTAL_BREAKPOINTS = [(0, "-narrow"), (100, "-wide")]
    VERTICAL_BREAKPOINTS = [(0, "-short"), (30, "-tall")]
    BINDINGS = [hotkey("Continuar", "next"), hotkey("Atrás", "back"),
                hotkey("Salir", "quit", priority=True)]

    def __init__(self, cfg: InstallConfig, hw: hardware.Hardware, catalog: Catalog, dry_run: bool,
                 project: dict, detect_location: bool = False) -> None:
        super().__init__()
        self.opened = time.monotonic()          # el tiempo total se cuenta desde aquí
        self.cfg = cfg
        self.hw = hw
        self.catalog = catalog
        self.profiles = load_profiles(base=cfg.base)
        self.dry_run = dry_run
        self.project = project
        self.online = False
        self.detect_location = detect_location   # GeoIP (en las pruebas, apagado: sin red)
        self.geo: "geo.Guess | None" = None
        self.region_locked = False               # el usuario eligió región a mano: no se pisa
        self.index = 0
        self.reached = 0
        self.panels = [cls() for cls in STEPS]
        self._mirrors_for: str | None = None     # país de la medición lanzada en segundo plano

    # --- mirrors en segundo plano ------------------------------------------------------------

    def prefetch_mirrors(self) -> None:
        """Con red, mide los mirrors del país elegido mientras se rellenan las pantallas (tarda
        20-40 s); al instalar, el paso de preparar reutiliza la medición en vez de esperarla.
        Si luego se cambia de país, se lanza otra; si no se llega a medir, se mide al instalar."""
        country = self.cfg.mirror_country or ""
        if self.cfg.base == "void":     # en Void no se miden (void_mirrors.py)
            return
        if self.dry_run or not self.online or self._mirrors_for == country or os.geteuid() != 0:
            return
        import subprocess

        from .backend.runner import child_env
        self._mirrors_for = country
        try:
            with open("/tmp/isoinstall-mirrors-prefetch.log", "a") as log:
                subprocess.Popen([sys.executable, "-m", "isoinstall.backend.mirrors", "live", "--reuse",
                                  *([country] if country else [])],
                                 stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                 start_new_session=True, env=child_env())
        except OSError:
            self._mirrors_for = None

    # --- ubicación (GeoIP) -------------------------------------------------------------------

    def locate(self) -> None:
        """Pregunta la ubicación en segundo plano; se repite al conectar la red si falló."""
        if self.detect_location and self.geo is None:
            self.run_worker(self._locate, thread=True, exclusive=True, group="geo")

    def _locate(self) -> None:
        tz = geo.lookup()
        if not tz:
            return
        from .backend import sysdata
        g = geo.guess(tz, sysdata.locales(), [c for c, _ in sysdata.xkb_layouts()],
                      sysdata.console_keymaps(), sysdata.COUNTRIES)
        self.call_from_thread(self.apply_geo, g)

    def apply_geo(self, g: "geo.Guess") -> None:
        """La zona horaria y los mirrors siguen a la ubicación; idioma y teclado, solo si la
        distro no trae los suyos (si los trae, el paso Región ofrece cambiarlos con un botón)."""
        self.geo = g
        if not self.region_locked:
            self.cfg.timezone = g.timezone
            self.cfg.mirror_country = g.country
            if "locale" not in self.project.get("defaults", {}):
                self.use_geo_language()
        region = self.panels[1]
        if region.is_mounted:
            region.load(self.cfg)
        self.prefetch_mirrors()

    def use_geo_language(self) -> None:
        g = self.geo
        if g is None:
            return
        self.cfg.locale = g.locale or self.cfg.locale
        self.cfg.xkb_layout = g.xkb_layout or self.cfg.xkb_layout
        self.cfg.keymap = g.keymap or self.cfg.keymap

    # --- estado común para los pasos ---------------------------------------------------------

    def driver_preview(self, nvidia: str | None = None) -> DriverPlan:
        sw = self.cfg.software if self.cfg.software is not None else self.catalog.defaults()
        multilib = "multilib" in self.catalog.resolve(sw)[2]
        return choose_drivers(self.hw.pci, self.hw.cpu_vendor, self.hw.laptop, multilib,
                              nvidia or self.cfg.nvidia_driver, self.cfg.kernel, base=self.cfg.base)

    def build_plan(self) -> Plan:
        scripts = sorted(str(p) for p in POST_DIR.glob("*.sh")) if POST_DIR.is_dir() else []
        return build_plan(self.cfg, self.hw, self.profiles, self.catalog, scripts)

    # --- interfaz ------------------------------------------------------------------------------

    def compose(self) -> ComposeResult:
        with Horizontal(id="topbar"):
            yield Static(f"[b]{self.cfg.distro_name}[/b]  ·  Instalador", id="topbar-title")
            if self.dry_run:
                yield Static(" MODO PRUEBA · no se toca ningún disco ", id="topbar-badge")
            yield Static("", id="topbar-step")
        with Horizontal(id="main"):
            yield OptionList(id="sidebar")
            with Vertical(id="content"):
                with ContentSwitcher(initial=self.panels[0].id, id="switcher"):
                    yield from self.panels
        with Horizontal(id="nav"):
            yield Button(f"← {underline_initial('Atrás')}", id="back")
            yield Static("", id="nav-spacer")
            yield Button("Siguiente", id="next", variant="primary")
        yield Footer()

    def on_mount(self) -> None:
        self.register_theme(Theme(name="isobuilder", dark=True,
                                  **{**DEFAULT_THEME, **self.project.get("theme", {})}))
        self.theme = "isobuilder"
        try:
            UI_MARKER.touch()
        except OSError:
            pass
        self._go(0)
        self.locate()

    def _render_sidebar(self) -> None:
        sb = self.query_one("#sidebar", OptionList)
        sb.clear_options()
        for i, panel in enumerate(self.panels):
            if i == self.index:
                text = f"[b]{i + 1:>2}  {panel.TITLE}[/b]"
            elif i < self.reached:
                text = f"[$success] ✓[/]  {panel.TITLE}"
            else:
                text = f"[dim]{i + 1:>2}  {panel.TITLE}[/dim]"
            sb.add_option(Option(text, id=str(i), disabled=i > self.reached))
        sb.highlighted = self.index

    def _go(self, index: int) -> None:
        self.prefetch_mirrors()                  # por si se acaba de elegir otro país
        self.index = index
        self.reached = max(self.reached, index)
        panel = self.panels[index]
        self.query_one("#switcher", ContentSwitcher).current = panel.id
        panel.load(self.cfg)
        panel.scroll_home(animate=False)
        self.query_one("#back", Button).disabled = index == 0
        last = index == len(self.panels) - 1
        nxt = self.query_one("#next", Button)
        nxt.label = (("Instalar (simulado)" if self.dry_run else "Instalar ahora") if last
                     else f"{self.panels[index + 1].TITLE} →")
        nxt.styles.min_width = len(str(nxt.label)) + 8   # que el texto no se parta en dos líneas
        self.query_one("#topbar-step", Static).update(f"Paso {index + 1} de {len(self.panels)}")
        nxt.variant = "error" if last and not self.dry_run else "primary"
        self._render_sidebar()

    def _leave_current(self) -> bool:
        errors = self.panels[self.index].save(self.cfg)
        for e in errors:
            self.notify(e, severity="error", timeout=8)
        return not errors

    def action_next(self) -> None:
        if not self._leave_current():
            return
        if self.index == len(self.panels) - 1:
            plan = self.panels[self.index].plan
            self.push_screen(InstallScreen(plan, self.dry_run))
            return
        self._go(self.index + 1)

    def action_back(self) -> None:
        if self.index > 0:
            self.panels[self.index].save(self.cfg)  # guarda lo escrito, aunque tenga errores
            self._go(self.index - 1)

    def check_action(self, action: str, parameters: tuple) -> bool | None:
        # Durante la instalación no hay pasos a los que ir: fuera del pie y sin efecto.
        if action in ("next", "back") and self.screen is not self.screen_stack[0]:
            return False
        return True

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "next":
            self.action_next()
        elif event.button.id == "back":
            self.action_back()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        if event.option_list.id != "sidebar":
            return
        target = int(event.option.id)
        if target == self.index or target > self.reached:
            return
        if target > self.index and not self._leave_current():
            return
        if target < self.index:
            self.panels[self.index].save(self.cfg)
        self._go(target)


# --- arranque ----------------------------------------------------------------------------------


def load_project() -> dict:
    try:
        return json.loads(PROJECT_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def initial_config(project: dict) -> InstallConfig:
    cfg = InstallConfig()
    cfg.base = distro.normalize(project.get("base"))
    cfg.distro_name = project.get("distro_name", cfg.distro_name)
    cfg.distro_id = project.get("distro_id", cfg.distro_id)
    cfg.hostname = project.get("distro_id", cfg.hostname)
    cfg.local_repo = project.get("local_repo", "")
    cfg.remote_repo = dict(project.get("remote_repo", {}))
    for key, value in project.get("defaults", {}).items():
        if hasattr(cfg, key) and not key.startswith("disk"):
            setattr(cfg, key, value)
    return cfg


def demo_hardware() -> hardware.Hardware:
    from .backend.drivers import PciDevice
    from .backend.hardware import ESP_GUID, GIB, Disk, Partition, largest_gap
    parts = [Partition("/dev/nvme0n1p1", 1, 2048, 204800, ESP_GUID, "1111", "vfat", "SYSTEM"),
             Partition("/dev/nvme0n1p2", 2, 206848, 32768, "e3c9e316-0b5c-4db8-817d-f92df00215ae"),
             Partition("/dev/nvme0n1p3", 3, 239616, 400 * GIB // 512, "ebd0a0a2-b9e5-4433-87c0-68b6b72699c7",
                       "3333", "ntfs", "Windows")]
    win = Disk("/dev/nvme0n1", 1000 * GIB, "Samsung SSD 990 PRO 1TB", table="gpt", partitions=parts,
               largest_free=largest_gap(parts, 2048, 1000 * GIB // 512 - 34))
    empty = Disk("/dev/sda", 500 * GIB, "Crucial MX500", largest_free=(2048, 500 * GIB // 512 - 4096))
    return hardware.Hardware(uefi=True, cpu_vendor="intel", gpus=["intel", "nvidia"],
                             pci=[PciDevice("0300", "8086", "a7a0"), PciDevice("0302", "10de", "2820"),
                                  PciDevice("0280", "8086", "51f1")],
                             laptop=True, disks=[win, empty])


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="isoinstall", description="Instalador de la distro")
    ap.add_argument("--dry-run", action="store_true", help="no ejecutar nada, solo mostrar")
    ap.add_argument("--demo", action="store_true", help="hardware simulado (implica --dry-run)")
    ap.add_argument("--config", help="JSON con las respuestas (exportado desde el resumen)")
    ap.add_argument("--yes", action="store_true", help="con --config: instalar sin interfaz")
    ap.add_argument("--base", choices=distro.BASES, help="(pruebas) instalador de Arch o de Void")
    args = ap.parse_args(argv)

    project = load_project()
    cfg = InstallConfig.load(args.config) if args.config else initial_config(project)
    if args.base:                       # probar el instalador de otra base en modo prueba
        cfg.base = args.base
    catalog = load_catalog(base=cfg.base)
    hw = demo_hardware() if args.demo else hardware.detect()

    live = distro.running_live()
    dry_run = args.dry_run or args.demo or not (live and os.geteuid() == 0)
    if not dry_run and not live:  # pragma: no cover - defensa extra
        dry_run = True

    if args.config and args.yes:
        return _unattended(cfg, hw, catalog, dry_run)

    IsoInstallApp(cfg, hw, catalog, dry_run, project, detect_location=not args.config).run()
    return 0


def _unattended(cfg: InstallConfig, hw, catalog: Catalog, dry_run: bool) -> int:
    from .backend.runner import Event, Executor, StepFailed, copy_log_to_target
    plan = build_plan(cfg, hw, load_profiles(base=cfg.base), catalog,
                      sorted(str(p) for p in POST_DIR.glob("*.sh")) if POST_DIR.is_dir() else [])

    def show(ev: Event) -> None:
        if ev.kind == "step-start":
            print(f"\n== [{ev.index + 1}/{ev.total}] {ev.text}", flush=True)
        elif ev.kind in ("command", "line"):
            print(("$ " if ev.kind == "command" else "  ") + ev.text, flush=True)
    try:
        Executor(show, dry_run=dry_run).run(plan.steps)
    except StepFailed as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        return 1
    if not dry_run:
        copy_log_to_target()
    print("\nInstalación terminada.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
