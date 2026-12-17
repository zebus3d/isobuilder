from __future__ import annotations

from pathlib import Path

from textual.app import ComposeResult
from textual.containers import Horizontal
from textual.widgets import Button, Input, Static

from ..backend.disk import PlanError
from ..backend.plan import Plan
from .base import StepPanel, field_label

# Textual quita los espacios al principio de línea; los de no separación se respetan.
INDENT = "\u00a0" * 14


class SummaryStep(StepPanel):
    TITLE = "Resumen"
    HELP = "Revisa todo. Puedes volver a cualquier paso desde el menú de la izquierda."

    def compose(self) -> ComposeResult:
        yield from self.heading()
        yield Static("", id="summary", classes="card")
        yield Static("", id="danger", classes="card danger")
        yield field_label("", "")
        yield Input(id="confirm")
        with Horizontal(classes="row"):
            yield Button("Exportar configuración (JSON)", id="export",
                         tooltip="Guarda las elecciones (sin contraseñas) para repetir la instalación "
                                 "sin preguntas: isoinstall --config fichero.json")

    def load(self, cfg) -> None:
        self.plan: Plan | None = None
        try:
            self.plan = self.state.build_plan()
        except PlanError as exc:
            self.query_one("#summary", Static).update(f"[red]No se puede instalar así:[/red]\n{exc}")
            self.query_one("#danger").display = False
            self.query_one("#confirm").display = False
            return
        hw, plan, d = self.state.hw, self.plan, cfg.disk
        modes = {"auto": "disco entero", "alongside": "junto al otro sistema", "manual": "manual"}
        selected = cfg.software if cfg.software is not None else self.state.catalog.defaults()
        names = [self.state.catalog.item(i).name for i in selected if self.state.catalog.item(i)]
        lines = [
            f"[b]Idioma        [/b]{cfg.locale} · teclado {cfg.xkb_layout} · {cfg.timezone}",
            f"[b]Disco         [/b]{d.device or 'particiones elegidas'} ({modes[d.mode]})",
            f"{INDENT}raíz {plan.layout.root} en {plan.layout.root_fs}"
            + (" con snapshots" if d.snapshots else "")
            + (f" · EFI {plan.layout.esp} en {plan.layout.esp_mount}" if plan.layout.esp else ""),
            f"[b]Arranque      [/b]{cfg.bootloader} ({'UEFI' if hw.uefi else 'BIOS'})",
            f"[b]Sistema       [/b]{cfg.kernel} · equipo «{cfg.hostname}» · shell {cfg.shell}",
            f"[b]Escritorio    [/b]{self.state.profiles[cfg.desktop].name}",
            f"[b]Software      [/b]{', '.join(names) or 'nada extra'}",
            "[b]Drivers       [/b]" + (f"\n{INDENT}".join(plan.drivers.notes) or "estándar"),
            f"[b]Usuario       [/b]{cfg.user.username}" + (" (sudo)" if cfg.user.sudo else "")
            + (" · root bloqueado" if cfg.lock_root else ""),
            f"[b]Paquetes      [/b]{len(plan.packages)} · servicios: {', '.join(plan.services)}",
        ]
        self.query_one("#summary", Static).update("\n".join(lines))
        danger = plan.destructive_commands()
        self.query_one("#danger").display = bool(danger)
        self.query_one("#danger", Static).update(
            "[b]Se borrarán datos con estas operaciones:[/b]\n" + "\n".join(f"\u00a0\u00a0{c}" for c in danger))
        confirm = self.query_one("#confirm", Input)
        confirm.display = bool(danger)
        confirm.value = ""
        self.confirm_word = d.device if d.mode == "auto" else "INSTALAR"
        confirm.placeholder = f"Escribe {self.confirm_word} para confirmar"
        self.query(".field-label").last().update(
            f"Para continuar escribe [b]{self.confirm_word}[/b]" if danger else "")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "export":
            path = Path("/tmp/isoinstall-config.json")
            path.write_text(self.state.cfg.to_json(), encoding="utf-8")
            self.app.notify(f"Guardado en {path} (sin contraseñas).")

    def save(self, cfg) -> list[str]:
        if self.plan is None:
            return ["Corrige los pasos anteriores."]
        if self.plan.destructive_commands() and \
                self.query_one("#confirm", Input).value.strip() != self.confirm_word:
            return [f"Escribe {self.confirm_word} para confirmar."]
        return []
