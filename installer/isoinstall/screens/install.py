from __future__ import annotations

import subprocess

from textual import work
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.screen import Screen
from textual.widgets import Button, Footer, OptionList, ProgressBar, RichLog, Static
from textual.widgets.option_list import Option

from ..backend.plan import Plan
from ..backend.runner import Event, Executor, StepFailed, copy_log_to_target

ICONS = {"pending": "[dim]○[/dim]", "running": "[yellow]●[/yellow]", "done": "[green]✔[/green]",
         "failed": "[red]✘[/red]"}


class InstallScreen(Screen):
    BINDINGS = [("ctrl+l", "toggle_log", "Ver/ocultar el log")]

    def __init__(self, plan: Plan, dry_run: bool) -> None:
        super().__init__()
        self.plan = plan
        self.dry_run = dry_run
        self.status = {s.key: "pending" for s in plan.steps}
        self.executor: Executor | None = None

    def compose(self) -> ComposeResult:
        yield Static("Instalando" + (" [reverse] MODO PRUEBA [/reverse]" if self.dry_run else ""),
                     id="install-title", classes="banner")
        with Horizontal(id="install-body"):
            with Vertical(id="install-steps"):
                yield OptionList(id="steps-list")
                yield ProgressBar(total=len(self.plan.steps), show_eta=False, id="progress")
            yield RichLog(id="log", markup=False, wrap=True, max_lines=5000)
        yield Static("", id="install-result", classes="card")
        with Horizontal(id="install-actions", classes="row"):
            yield Button("Reiniciar", id="reboot", variant="primary")
            yield Button("Apagar", id="poweroff")
            yield Button("Abrir una terminal", id="shell")
            yield Button("Salir del instalador", id="quit")
        yield Footer()

    def on_mount(self) -> None:
        self._render_steps()
        self.query_one("#install-actions").display = False
        self.query_one("#install-result").display = False
        self.run_install()

    def _render_steps(self) -> None:
        ol = self.query_one("#steps-list", OptionList)
        ol.clear_options()
        for s in self.plan.steps:
            ol.add_option(Option(f"{ICONS[self.status[s.key]]} {s.title}", id=s.key))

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
        log = self.query_one("#log", RichLog)
        if ev.kind == "step-start":
            self.status[ev.step] = "running"
            self._render_steps()
            log.write(f"━━ {ev.text} ━━")
        elif ev.kind == "step-done":
            self.status[ev.step] = "done"
            self._render_steps()
            self.query_one("#progress", ProgressBar).progress = ev.index
        elif ev.kind == "command":
            log.write(f"$ {ev.text}")
        elif ev.kind == "line":
            log.write(ev.text)
        elif ev.kind == "failed":
            self.status[ev.step] = "failed"
            self._render_steps()

    def _finished(self, ok: bool, error: str) -> None:
        result = self.query_one("#install-result", Static)
        result.display = True
        if ok:
            result.update("[green b]Instalación terminada.[/green b] Quita el USB y reinicia." +
                          ("\n(Modo prueba: no se ha tocado nada.)" if self.dry_run else ""))
        else:
            for k, v in self.status.items():
                if v == "running":
                    self.status[k] = "failed"
            self._render_steps()
            result.add_class("danger")
            result.update(f"[red b]La instalación ha fallado.[/red b]\n{error}\n"
                          "El log completo está en /tmp/isoinstall.log. Puedes abrir una terminal "
                          "para investigar y repetir.")
        self.query_one("#install-actions").display = True
        self.query_one("#reboot").display = ok and not self.dry_run
        self.query_one("#poweroff").display = not self.dry_run

    def action_toggle_log(self) -> None:
        log = self.query_one("#log")
        log.display = not log.display

    def on_button_pressed(self, event: Button.Pressed) -> None:
        match event.button.id:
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
