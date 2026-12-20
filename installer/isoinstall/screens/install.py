"""Pantalla de instalación: un panel tranquilo con el paso actual y el progreso.

Los comandos y su salida (lo que interesa a quien sabe) quedan detrás de «Ver detalles
técnicos» (Alt+D); a quien instala le basta con saber en qué paso va y cuánto falta.
"""

from __future__ import annotations

import subprocess
import time

from rich.table import Table
from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.screen import Screen
from textual.widgets import Button, Footer, OptionList, ProgressBar, RichLog, Static
from textual.widgets.option_list import Option

from ..keys import hotkey, underline_initial
from ..backend import distro
from ..backend.plan import Plan
from ..backend.runner import Event, Executor, StepFailed, copy_log_to_target

ICONS = {"pending": ("○", "dim"), "running": ("●", "bold"), "done": ("✓", "green"),
         "failed": ("✗", "bold red")}

TIPS = [
    "Puedes dejarlo solo: según la conexión tarda entre 5 y 20 minutos.",
    "Se descargan las versiones más recientes de todo; al terminar el sistema ya está al día.",
    "Los programas los podrás cambiar después desde Discover o con pacman.",
    "Con btrfs y snapshots, si una actualización sale mal puedes volver atrás desde el menú "
    "de arranque.",
]
TIPS_VOID = [
    TIPS[0], TIPS[1],
    "Los programas los podrás cambiar después con xbps-install y xbps-remove (o desde Discover).",
    "Void no usa systemd: los servicios se gestionan con runit (sv status, sv restart…).",
]


class InstallScreen(Screen):
    BINDINGS = [hotkey("Detalles técnicos", "toggle_log")]

    def __init__(self, plan: Plan, dry_run: bool) -> None:
        super().__init__()
        self.plan = plan
        self.dry_run = dry_run
        self.status = {s.key: "pending" for s in plan.steps}
        self.titles = {s.key: s.title for s in plan.steps}
        self.executor: Executor | None = None
        self.started = time.monotonic()            # empieza la instalación
        self.opened = self.started                 # se abrió el instalador (on_mount lo corrige)
        self.ended: float | None = None            # al terminar, el reloj se para
        self.step_start: dict[str, float] = {}     # cuándo empezó cada paso
        self.step_time: dict[str, float] = {}      # cuánto tardó cada paso ya terminado
        self.current = ""
        self.log_lines: list[str] = []     # todo lo escrito en el log (el RichLog oculto no lo pinta aún)

    def compose(self) -> ComposeResult:
        with Horizontal(id="topbar"):
            yield Static("", id="topbar-title")
            if self.dry_run:
                yield Static(" MODO PRUEBA · no se toca ningún disco ", id="topbar-badge")
            yield Static("", id="topbar-step")
        with Horizontal(id="install-body"):
            yield OptionList(id="steps-list")
            with Vertical(id="install-main"):
                with Vertical(id="install-now", classes="banner"):
                    yield Static("", id="now-title")
                    yield Static("", id="now-detail")
                    with Horizontal(id="progress-row"):   # la barra y el tiempo del paso en marcha
                        yield ProgressBar(total=len(self.plan.steps), show_eta=False, id="progress")
                        yield Static("", id="install-clock")
                yield Static("", id="install-tip", classes="step-help")
                yield Static("", id="install-result", classes="banner")
                yield RichLog(id="log", markup=False, wrap=True, max_lines=5000)
        with Horizontal(id="install-actions"):
            yield Button("Ver detalles técnicos", id="toggle-log")
            yield Static("", id="nav-spacer")
            yield Button("Abrir una terminal", id="shell")
            yield Button(underline_initial("Salir del instalador"), id="quit")
            yield Button("Apagar", id="poweroff")
            yield Button("Reiniciar ahora", id="reboot", variant="primary")
        yield Footer()

    def on_mount(self) -> None:
        name = getattr(self.app, "cfg", None)
        self.query_one("#topbar-title", Static).update(
            f"[b]{name.distro_name if name else ''}[/b]  ·  Instalando")
        self._render_steps()
        self.query_one("#log").display = False
        self.query_one("#install-result").display = False
        for wid in ("#shell", "#quit", "#poweroff", "#reboot"):
            self.query_one(wid).display = False
        self.query_one("#now-title", Static).update(Text("Preparando…", style="bold"))
        self.opened = getattr(self.app, "opened", self.started)
        self._tick()
        self.set_interval(1, self._tick)
        self.set_interval(12, self._next_tip)
        self.tip = -1
        self._next_tip()
        self.run_install()

    # --- vista ---------------------------------------------------------------------------------

    def _render_steps(self) -> None:
        ol = self.query_one("#steps-list", OptionList)
        ol.clear_options()
        for s in self.plan.steps:
            ol.add_option(Option(self._step_prompt(s.key), id=s.key))

    def _step_seconds(self, key: str) -> float | None:
        if key in self.step_time:
            return self.step_time[key]
        if key in self.step_start:
            return (self.ended or time.monotonic()) - self.step_start[key]
        return None

    def _step_prompt(self, key: str) -> Table:
        """Icono, nombre del paso y, a la derecha, lo que tardó (o lleva, si está en marcha)."""
        status = self.status[key]
        icon, style = ICONS[status]
        title = Text.assemble((f" {icon}  ", style), (self.titles[key], "bold" if status == "running"
                                                     else "dim" if status == "pending" else ""))
        secs = self._step_seconds(key)
        grid = Table.grid(expand=True)
        grid.add_column(ratio=1)
        grid.add_column(justify="right", no_wrap=True)
        grid.add_row(title, Text(self._clock(secs) if secs is not None else "",
                                 style="bold" if status == "running" else "dim"))
        return grid

    @staticmethod
    def _clock(seconds: float) -> str:
        h, rest = divmod(int(seconds), 3600)
        m, s = divmod(rest, 60)
        return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"

    def _tick(self) -> None:
        now = self.ended or time.monotonic()
        done = sum(1 for v in self.status.values() if v == "done")
        self.query_one("#topbar-step", Static).update(
            f"{done} de {len(self.status)} pasos  ·  tiempo total {self._clock(now - self.opened)}")
        running = next((k for k, v in self.status.items() if v == "running"), None)
        clock = self.query_one("#install-clock", Static)
        clock.update(f"este paso {self._clock(now - self.step_start[running])}"
                     if running in self.step_start else "")
        if running:
            self.query_one("#steps-list", OptionList).replace_option_prompt(
                running, self._step_prompt(running))

    def _next_tip(self) -> None:
        tips = TIPS_VOID if getattr(getattr(self.app, "cfg", None), "base", "") == "void" else TIPS
        self.tip = (self.tip + 1) % len(tips)
        self.query_one("#install-tip", Static).update(f"[i]{tips[self.tip]}[/i]")

    @work(thread=True, exclusive=True)
    def run_install(self) -> None:
        def on_event(ev: Event) -> None:
            self.app.call_from_thread(self._on_event, ev)
        self.executor = Executor(on_event, dry_run=self.dry_run)
        try:
            self.executor.run(self.plan.steps)
        except StepFailed as exc:
            self.app.call_from_thread(self._finished, False, str(exc))
            return
        except Exception as exc:  # noqa: BLE001 - mostrarlo en pantalla, no romper la TUI
            self.app.call_from_thread(self._finished, False, f"Error inesperado: {exc}")
            return
        if not self.dry_run:
            copy_log_to_target()
        self.app.call_from_thread(self._finished, True, "")

    def _on_event(self, ev: Event) -> None:
        if ev.kind == "step-start":
            self.status[ev.step] = "running"
            self.step_start[ev.step] = time.monotonic()
            self.current = ev.text
            self._render_steps()
            self.query_one("#now-title", Static).update(
                Text.assemble((f"Paso {ev.index + 1} de {ev.total}  ", "dim"), (ev.text, "bold")))
            self.query_one("#now-detail", Static).update("")
            self._log(f"━━ {ev.text} ━━")
        elif ev.kind == "step-done":
            self.status[ev.step] = "done"
            if ev.step in self.step_start:
                self.step_time[ev.step] = time.monotonic() - self.step_start[ev.step]
            self._render_steps()
            self.query_one("#progress", ProgressBar).progress = ev.index + 1
            self._tick()
        elif ev.kind in ("command", "line"):
            self._log(("$ " if ev.kind == "command" else "") + ev.text)
            # Una línea de lo que está pasando, sin agobiar: lo último que dijo el comando.
            last = ev.text.strip().splitlines()[-1] if ev.text.strip() else ""
            if last:
                self.query_one("#now-detail", Static).update(Text(last[:200], style="dim",
                                                                  no_wrap=True, overflow="ellipsis"))
        elif ev.kind == "failed":
            self.status[ev.step] = "failed"
            if ev.step in self.step_start:
                self.step_time[ev.step] = time.monotonic() - self.step_start[ev.step]
            self._render_steps()

    def _log(self, line: str) -> None:
        self.log_lines.append(line)
        self.query_one("#log", RichLog).write(line)

    def _finished(self, ok: bool, error: str) -> None:
        self.ended = time.monotonic()
        self._tick()
        took = (f"\n\nTiempo total: {self._clock(self.ended - self.opened)} desde que abriste el "
                f"instalador (la instalación en sí: {self._clock(self.ended - self.started)}).")
        self.query_one("#install-now").display = False
        self.query_one("#install-tip").display = False
        result = self.query_one("#install-result", Static)
        result.display = True
        if ok:
            name = self.app.cfg.distro_name if hasattr(self.app, "cfg") else "El sistema"
            result.update(Text.assemble(
                ("✓  Instalación terminada\n\n", "bold green"),
                f"{name} ya está instalado. Quita el USB y reinicia para empezar a usarlo.",
                (took, "dim"),
                ("\n(Modo prueba: no se ha tocado ningún disco.)" if self.dry_run else "", "dim")))
        else:
            for k, v in self.status.items():
                if v == "running":
                    self.status[k] = "failed"
            self._render_steps()
            result.add_class("failed")
            result.update(Text.assemble(
                ("✗  La instalación no ha podido terminar\n\n", "bold red"), f"{error}\n\n",
                ("Todo lo que pasó está en /tmp/isoinstall.log (y en «Ver detalles técnicos»). "
                 "Puedes abrir una terminal para investigarlo, o apagar y volver a intentarlo.",
                 "dim")))
            self.query_one("#log").display = True
        self.query_one("#shell").display = not ok
        self.query_one("#quit").display = True
        self.query_one("#poweroff").display = not self.dry_run
        self.query_one("#reboot").display = ok and not self.dry_run

    # --- acciones ------------------------------------------------------------------------------

    def action_toggle_log(self) -> None:
        log = self.query_one("#log")
        log.display = not log.display
        self.query_one("#toggle-log", Button).label = (
            "Ocultar detalles técnicos" if log.display else "Ver detalles técnicos")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        match event.button.id:
            case "toggle-log":
                self.action_toggle_log()
            case "reboot":
                subprocess.run(distro.power_command("reboot"))
            case "poweroff":
                subprocess.run(distro.power_command("poweroff"))
            case "shell":
                with self.app.suspend():
                    print("Escribe 'exit' para volver al instalador. El sistema instalado está en /mnt.")
                    subprocess.run(["bash", "-l"])
            case "quit":
                self.app.exit()
