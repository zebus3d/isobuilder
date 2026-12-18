from __future__ import annotations

from pathlib import Path

from rich.table import Table
from textual.app import ComposeResult
from textual.containers import Horizontal
from textual.widgets import Button, Checkbox, Static

from ..backend.disk import PlanError
from ..backend.plan import Plan
from ..backend.hardware import human_size
from .base import StepPanel


class SummaryStep(StepPanel):
    TITLE = "Resumen"
    HELP = "Revisa todo. Puedes volver a cualquier paso desde el menú de la izquierda."

    def compose(self) -> ComposeResult:
        yield from self.heading()
        yield Static("", id="summary", classes="card")
        yield Static("", id="danger", classes="notice danger")
        yield Checkbox("", id="confirm")
        with Horizontal(classes="row"):
            yield Button("Exportar configuración (JSON)", id="export",
                         tooltip="Guarda las elecciones (sin contraseñas) para repetir la instalación "
                                 "sin preguntas: isoinstall --config fichero.json")

    def load(self, cfg) -> None:
        self.plan: Plan | None = None
        try:
            self.plan = self.state.build_plan()
        except PlanError as exc:
            self.query_one("#summary", Static).update(
                f"[b $error]Falta algo para poder instalar[/b $error]\n\n{exc}\n\n"
                "[dim]Vuelve a ese paso desde el menú de la izquierda.[/dim]")
            self.query_one("#danger").display = False
            self.query_one("#confirm").display = False
            return
        hw, plan, d = self.state.hw, self.plan, cfg.disk
        modes = {"auto": "disco entero", "alongside": "junto al otro sistema", "manual": "manual"}
        selected = cfg.software if cfg.software is not None else self.state.catalog.defaults()
        names = [self.state.catalog.item(i).name for i in selected if self.state.catalog.item(i)]
        table = Table.grid(padding=(0, 3))
        table.add_column(style="bold", no_wrap=True)
        table.add_column()
        where = "particiones elegidas a mano" if d.mode == "manual" else f"{d.device} · {modes[d.mode]}"
        disk_line = f"{where}\n" \
            f"raíz {plan.layout.root} en {plan.layout.root_fs}" \
            + (" con snapshots" if d.snapshots else "") \
            + (f" · EFI {plan.layout.esp} en {plan.layout.esp_mount}" if plan.layout.esp else "")
        if d.mode == "manual":
            from ..backend.partedit import changes
            disk_line += "".join(f"\n· {c}" for c in changes(d, hw.disks))
        user = cfg.user.username + (" · administrador (sudo)" if cfg.user.sudo else "") \
            + (" · root bloqueado" if cfg.lock_root else "")
        rows = [
            ("Idioma", f"{cfg.locale} · teclado {cfg.xkb_layout} · {cfg.timezone}"),
            ("Disco", disk_line),
            ("Arranque", f"{cfg.bootloader} ({'UEFI' if hw.uefi else 'BIOS'})"),
            ("Sistema", f"{cfg.kernel} · equipo «{cfg.hostname}» · shell {cfg.shell}"),
            ("Escritorio", self.state.profiles[cfg.desktop].name),
            ("Programas", ", ".join(names) or "nada extra"),
            ("Drivers", "\n".join(plan.drivers.notes) or "los libres de siempre"),
            ("Usuario", user),
            ("En total", f"{len(plan.packages)} paquetes · servicios: {', '.join(plan.services)}"),
        ]
        for i, (key, value) in enumerate(rows):
            if i:
                table.add_row("", "")   # una línea en blanco entre apartados: no se mezclan
            table.add_row(key, value)
        self.query_one("#summary", Static).update(table)
        danger = plan.destructive_commands()
        self.query_one("#danger").display = bool(danger)
        self.query_one("#danger", Static).update(
            "[b]Se borrarán datos con estas operaciones:[/b]\n" + "\n".join(f"\u00a0\u00a0{c}" for c in danger))
        # Confirmar con una casilla que dice en palabras qué se borra (antes había que escribir
        # el nombre del disco: un trámite que no explica nada).
        confirm = self.query_one("#confirm", Checkbox)
        confirm.display = bool(danger)
        confirm.value = False
        disk = hw.disk(d.device)
        if d.mode == "auto" and disk:
            what = f"Sí, borrar todo lo que hay en {disk.model or disk.path} ({human_size(disk.size)}) " \
                   f"e instalar {cfg.distro_name}"
        else:
            what = f"Sí, hacer estos cambios en el disco e instalar {cfg.distro_name}"
        confirm.label = what

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "export":
            path = Path("/tmp/isoinstall-config.json")
            path.write_text(self.state.cfg.to_json(), encoding="utf-8")
            self.app.notify(f"Guardado en {path} (sin contraseñas).")

    def save(self, cfg) -> list[str]:
        if self.plan is None:
            return ["Corrige los pasos anteriores."]
        if self.plan.destructive_commands() and not self.query_one("#confirm", Checkbox).value:
            return ["Marca la casilla de confirmación para instalar."]
        return []
