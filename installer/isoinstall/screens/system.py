from __future__ import annotations

from textual.app import ComposeResult
from textual.containers import Horizontal
from textual.widgets import Input, Select, Static, Switch

from .base import StepPanel, field_label

NVIDIA_CHOICES = [("Automático (recomendado)", "auto"),
                  ("nvidia-open: Turing / RTX 20xx y posteriores", "open"),
                  ("580xx: Maxwell, Pascal, Volta (GTX 9xx / 10xx)", "580xx"),
                  ("470xx: Kepler (GTX 6xx / 7xx)", "470xx"),
                  ("nouveau (libre)", "nouveau")]


class SystemStep(StepPanel):
    TITLE = "Sistema y drivers"

    def compose(self) -> ComposeResult:
        yield from self.heading()
        yield field_label("Nombre del equipo", "Cómo se verá en la red. Minúsculas, números y guiones.")
        yield Input(id="hostname", restrict=r"[a-z0-9-]*", max_length=32)
        yield field_label("Kernel")
        yield Select([("linux (el estándar, recomendado)", "linux"),
                      ("linux-lts (soporte largo, más conservador)", "linux-lts"),
                      ("linux-zen (ajustado para escritorio y juegos)", "linux-zen")],
                     id="kernel", allow_blank=False)
        yield field_label("Gestor de arranque")
        yield Select([("GRUB (recomendado: snapshots, dual boot, BIOS)", "grub"),
                      ("systemd-boot (solo UEFI, sencillo y rápido)", "systemd-boot")],
                     id="bootloader", allow_blank=False)
        yield field_label("Shell del usuario")
        yield Select([("bash", "bash"), ("zsh", "zsh"), ("fish", "fish")], id="shell", allow_blank=False)
        yield Static("Drivers", classes="section")
        with Horizontal(classes="row"):
            yield Switch(id="drivers")
            yield Static("Instalar los mejores drivers para este equipo (incluidos privativos)",
                         classes="switch-label")
        yield Static("", id="drivers-detected", classes="card")
        yield field_label("Driver NVIDIA", "Solo si lo detectado no es lo que quieres.")
        yield Select(NVIDIA_CHOICES, id="nvidia", allow_blank=False)

    def load(self, cfg) -> None:
        self.query_one("#hostname", Input).value = cfg.hostname
        self.query_one("#kernel", Select).value = cfg.kernel
        self.query_one("#bootloader", Select).value = cfg.bootloader
        self.query_one("#shell", Select).value = cfg.shell
        self.query_one("#drivers", Switch).value = cfg.gpu_drivers
        self.query_one("#nvidia", Select).value = cfg.nvidia_driver
        has_nvidia = any(d.vendor == "10de" and d.is_display for d in self.state.hw.pci)
        self.query_one("#nvidia", Select).display = has_nvidia
        self._show_detected()

    def _show_detected(self) -> None:
        preview = self.state.driver_preview(self.query_one("#nvidia", Select).value)
        text = "\n".join(f"• {n}" for n in preview.notes) or "• Nada especial: firmware estándar"
        text += f"\n\n[dim]{', '.join(preview.packages)}[/dim]"
        self.query_one("#drivers-detected", Static).update(text)

    def on_select_changed(self, event: Select.Changed) -> None:
        if event.select.id == "nvidia":
            self._show_detected()

    def save(self, cfg) -> list[str]:
        cfg.hostname = self.query_one("#hostname", Input).value.strip()
        cfg.kernel = self.query_one("#kernel", Select).value
        cfg.bootloader = self.query_one("#bootloader", Select).value
        cfg.shell = self.query_one("#shell", Select).value
        cfg.gpu_drivers = self.query_one("#drivers", Switch).value
        cfg.nvidia_driver = self.query_one("#nvidia", Select).value
        errors = []
        if not cfg.hostname:
            errors.append("Pon un nombre al equipo.")
        if cfg.bootloader == "systemd-boot":
            if not self.state.hw.uefi:
                errors.append("systemd-boot necesita UEFI; este equipo arranca en BIOS.")
            if cfg.disk.snapshots:
                errors.append("Arrancar desde snapshots necesita GRUB (o desactiva las snapshots).")
        return errors
