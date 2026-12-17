from __future__ import annotations

from textual.app import ComposeResult
from textual.widgets import Static

from ..backend.hardware import human_size
from ..backend.sysdata import memory_bytes
from .base import StepPanel


class WelcomeStep(StepPanel):
    TITLE = "Bienvenida"

    def compose(self) -> ComposeResult:
        yield Static("", id="welcome-banner", classes="banner")
        yield Static("", id="welcome-hw", classes="card")
        yield Static(
            "Este asistente te guía paso a paso. Puedes volver atrás en cualquier momento con "
            "el menú de la izquierda o con [b]Atrás[/b]. [b]No se toca ningún disco hasta que "
            "confirmes en el último paso.[/b]\n\n"
            "Ratón y teclado: [b]Tab[/b] cambia de control, [b]Intro[/b] acepta, "
            "[b]Ctrl+N[/b] siguiente, [b]Ctrl+B[/b] atrás, [b]Ctrl+Q[/b] salir.",
            classes="step-help")

    def load(self, cfg) -> None:
        hw = self.state.hw
        self.query_one("#welcome-banner", Static).update(
            f"[b]{cfg.distro_name}[/b]\nInstalador" + ("   [reverse] MODO PRUEBA [/reverse]"
                                                      if self.state.dry_run else ""))
        notes = self.state.driver_preview().notes or ["firmware estándar"]
        lines = [
            f"Arranque      {'UEFI' if hw.uefi else 'BIOS (legacy)'}",
            f"Procesador    {hw.cpu_vendor.upper() or 'desconocido'}",
            f"Memoria       {human_size(memory_bytes())}",
            f"Tipo          {'Portátil' if hw.laptop else 'Sobremesa'}"
            + (f" · máquina virtual ({hw.virtual_machine})" if hw.virtual_machine else ""),
            f"Discos        {len(hw.disks)}",
            "Drivers       " + (("\n" + "\u00a0" * 14).join(notes)),
        ]
        self.query_one("#welcome-hw", Static).update("\n".join(lines))
