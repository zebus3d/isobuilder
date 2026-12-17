"""Pantalla de instalación: un panel tranquilo con el paso actual y el progreso.

Los comandos y su salida (lo que interesa a quien sabe) quedan detrás de «Ver detalles
técnicos» (Alt+D); a quien instala le basta con saber en qué paso va y cuánto falta.
"""

from __future__ import annotations

import subprocess
import time

from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.screen import Screen
from textual.widgets import Button, Footer, OptionList, ProgressBar, RichLog, Static
from textual.widgets.option_list import Option

from ..keys import hotkey, underline_initial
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


class InstallScreen(Screen):
    BINDINGS = [hotkey("Detalles técnicos", "toggle_log")]

    def __init__(self, plan: Plan, dry_run: bool) -> None:
        super().__init__()
        self.plan = plan
        self.dry_run = dry_run
        self.status = {s.key: "pending" for s in plan.steps}
        self.titles = {s.key: s.title for s in plan.steps}
        self.executor: Executor | None = None
        self.started = time.monotonic()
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
                    yield ProgressBar(total=len(self.plan.steps), show_eta=False, id="progress")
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
            icon, style = ICONS[self.status[s.key]]
            text = Text.assemble((f" {icon}  ", style), (s.title, "bold" if self.status[s.key] == "running"
                                                         else "dim" if self.status[s.key] == "pending"
                                                         else ""))
            ol.add_option(Option(text, id=s.key))

    def _tick(self) -> None:
        mins, secs = divmod(int(time.monotonic() - self.started), 60)
        done = sum(1 for v in self.status.values() if v == "done")
        self.query_one("#topbar-step", Static).update(
            f"{done} de {len(self.status)} pasos  ·  {mins}:{secs:02d}")

    def _next_tip(self) -> None:
        self.tip = (self.tip + 1) % len(TIPS)
        self.query_one("#install-tip", Static).update(f"[i]{TIPS[self.tip]}[/i]")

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
            self.current = ev.text
            self._render_steps()
            self.query_one("#now-title", Static).update(
                Text.assemble((f"Paso {ev.index + 1} de {ev.total}  ", "dim"), (ev.text, "bold")))
            self.query_one("#now-detail", Static).update("")
            self._log(f"━━ {ev.text} ━━")
        elif ev.kind == "step-done":
            self.status[ev.step] = "done"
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
            self._render_steps()

    def _log(self, line: str) -> None:
        self.log_lines.append(line)
        self.query_one("#log", RichLog).write(line)

    def _finished(self, ok: bool, error: str) -> None:
        self._tick()
        self.query_one("#install-now").display = False
        self.query_one("#install-tip").display = False
        result = self.query_one("#install-result", Static)
        result.display = True
        if ok:
            name = self.app.cfg.distro_name if hasattr(self.app, "cfg") else "El sistema"
            result.update(Text.assemble(
                ("✓  Instalación terminada\n\n", "bold green"),
                f"{name} ya está instalado. Quita el USB y reinicia para empezar a usarlo.",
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
                subprocess.run(["systemctl", "reboot"])
            case "poweroff":
                subprocess.run(["systemctl", "poweroff"])
            case "shell":
                with self.app.suspend():
                    print("Escribe 'exit' para volver al instalador. El sistema instalado está en /mnt.")
                    subprocess.run(["bash", "-l"])
            case "quit":
                self.app.exit()
