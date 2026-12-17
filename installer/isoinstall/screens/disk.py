from __future__ import annotations

import subprocess

from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.widgets import Button, Checkbox, Input, RadioButton, RadioSet, Select, Static, Switch

from ..backend.config import PartitionAssignment
from ..backend.hardware import GIB, detect_disks, human_size
from .base import StepPanel, field_label
from .diskbar import picture

MODES = [("auto", "Usar el disco entero (borra todo lo que tenga)"),
         ("alongside", "Instalar junto a otro sistema (Windows u otro Linux), en el espacio libre"),
         ("manual", "Manual: particiono yo y elijo dónde va cada cosa")]
MOUNTPOINTS = [("— no usar —", ""), ("/", "/"), ("/home", "/home"), ("/efi (EFI)", "/efi"),
               ("/boot", "/boot"), ("/var", "/var"), ("swap", "swap")]
FILESYSTEMS = [("btrfs", "btrfs"), ("ext4", "ext4"), ("xfs", "xfs"), ("vfat (EFI)", "vfat"),
               ("swap", "swap")]


class DiskStep(StepPanel):
    TITLE = "Disco"
    HELP = "Elige cómo instalar. Nada se borra hasta confirmar en el resumen."

    def compose(self) -> ComposeResult:
        yield from self.heading()
        with RadioSet(id="disk-mode"):
            for key, label in MODES:
                yield RadioButton(label, name=key)
        with Vertical(id="disk-target"):
            yield field_label("Disco")
            yield Select([], id="disk-device", allow_blank=True, prompt="Elige un disco")
            yield Static("", id="disk-info", classes="card")
            yield Static("", id="disk-warning", classes="notice danger")
        with Vertical(id="disk-alongside"):
            yield field_label("Tamaño para el nuevo sistema (GiB)",
                              "0 = todo el hueco libre más grande del disco.")
            yield Input("0", id="root-size", type="integer")
        with Vertical(id="disk-manual"):
            with Horizontal(classes="row"):
                yield Select([], id="cfdisk-device", allow_blank=True, prompt="Disco")
                yield Button("Particionar con cfdisk", id="cfdisk",
                             tooltip="Abre cfdisk. Al salir se vuelven a leer las particiones.")
            yield Static("Asigna un punto de montaje a cada partición que quieras usar. "
                         "Hacen falta / y, con UEFI, una partición EFI en /efi.", classes="step-help")
            yield Vertical(id="part-rows")
        with Vertical(id="disk-fs"):
            yield field_label("Sistema de ficheros de la raíz")
            yield Select([("btrfs (recomendado: snapshots y compresión)", "btrfs"), ("ext4", "ext4"),
                          ("xfs", "xfs")], id="fs", allow_blank=False)
            with Horizontal(classes="row"):
                yield Switch(id="snapshots")
                yield Static("Snapshots automáticas (snapper) y arrancar desde ellas en GRUB",
                             classes="switch-label")
        with Horizontal(classes="row"):
            yield Switch(id="zram")
            yield Static("Swap comprimida en memoria (zram)", classes="switch-label")

    # --- carga ---------------------------------------------------------------------------------

    def load(self, cfg) -> None:
        d = cfg.disk
        for btn in self.query_one("#disk-mode", RadioSet).query(RadioButton):
            btn.value = btn.name == d.mode
        options = [(disk.describe() + ("  [extraíble]" if disk.removable else ""), disk.path)
                   for disk in self.state.hw.disks]
        sel = self.query_one("#disk-device", Select)
        sel.set_options(options)
        if d.device in {p for _, p in options}:
            sel.value = d.device
        elif options:
            sel.value = self._suggested_disk()
        cf = self.query_one("#cfdisk-device", Select)
        cf.set_options(options)
        if options:
            cf.value = d.device or options[0][1]
        self.query_one("#root-size", Input).value = str(d.root_size_gib)
        self.query_one("#fs", Select).value = d.filesystem
        self.query_one("#snapshots", Switch).value = d.snapshots
        self.query_one("#zram", Switch).value = d.swap == "zram"
        self._rebuild_rows(d.partitions)
        self._refresh()

    def _suggested_disk(self) -> str:
        """Un disco interno vacío si lo hay; si no, el interno más grande."""
        internal = [d for d in self.state.hw.disks if not d.removable] or self.state.hw.disks
        empty = [d for d in internal if not d.partitions]
        return max(empty or internal, key=lambda d: d.size).path

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "root-size":
            self._update_info()

    def _mode(self) -> str:
        pressed = self.query_one("#disk-mode", RadioSet).pressed_button
        return pressed.name if pressed else "auto"

    def _refresh(self) -> None:
        mode = self._mode()
        self.query_one("#disk-target").display = mode != "manual"
        self.query_one("#disk-alongside").display = mode == "alongside"
        self.query_one("#disk-manual").display = mode == "manual"
        self.query_one("#fs", Select).display = mode != "manual"
        is_btrfs = mode == "manual" and any(
            a.mountpoint == "/" and a.filesystem == "btrfs" for a in self._assignments()) \
            or mode != "manual" and self.query_one("#fs", Select).value == "btrfs"
        snap = self.query_one("#snapshots", Switch)
        snap.disabled = not is_btrfs
        self._update_info()

    def _update_info(self) -> None:
        info = self.query_one("#disk-info", Static)
        warn = self.query_one("#disk-warning", Static)
        disk = self.state.hw.disk(self.query_one("#disk-device", Select).value or "")
        mode = self._mode()
        info.display = disk is not None
        warn.display = False
        if disk is None:
            return
        try:
            size = int(self.query_one("#root-size", Input).value or 0)
        except ValueError:
            size = 0
        # Ancho útil de la tarjeta menos la columna «Después» y los márgenes.
        width = max(30, min(72, min(96, self.content_size.width or 80) - 22))
        info.update(picture(disk, mode, self.state.cfg.distro_name, size, width,
                            self.app.current_theme.primary))
        if mode == "auto" and disk.partitions:
            warn.update(f"Se borrará todo lo que hay en {disk.model or disk.path} "
                        f"({human_size(disk.size)}), incluidos otros sistemas y tus archivos.")
            warn.display = True
        elif mode == "alongside" and disk.largest_free_bytes < 20 * GIB:
            warn.update(f"Solo hay {human_size(disk.largest_free_bytes)} libres y hacen falta 20 GiB. "
                        "Haz sitio antes reduciendo la partición del otro sistema desde ese sistema.")
            warn.display = True

    def on_radio_set_changed(self, _event) -> None:
        self._refresh()

    def on_select_changed(self, event: Select.Changed) -> None:
        if event.select.id in ("disk-device", "fs") or (event.select.id or "").startswith("mp-") \
                or (event.select.id or "").startswith("fs-"):
            self._refresh()

    # --- particionado manual -----------------------------------------------------------------

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id != "cfdisk":
            return
        dev = self.query_one("#cfdisk-device", Select).value
        if self.state.dry_run:
            self.app.notify("En modo prueba no se abre cfdisk.", severity="warning")
            return
        with self.app.suspend():
            subprocess.run(["cfdisk", dev])
        self.state.hw.disks = detect_disks()
        self._rebuild_rows(self._assignments())

    def _rebuild_rows(self, current: list[PartitionAssignment]) -> None:
        by_path = {a.path: a for a in current}
        rows = self.query_one("#part-rows", Vertical)
        rows.remove_children()
        for disk in self.state.hw.disks:
            for i, p in enumerate(disk.partitions):
                a = by_path.get(p.path)
                safe = p.path.replace("/", "_")
                fs_default = a.filesystem if a else ("vfat" if p.is_esp else
                                                     p.fstype if p.fstype in {"btrfs", "ext4", "xfs", "swap"}
                                                     else "ext4")
                row = Horizontal(
                    Static(f"{p.path}\n{human_size(p.size * disk.sector_size)} {p.fstype or ''}",
                           classes="part-name"),
                    Select(MOUNTPOINTS, id=f"mp-{safe}", allow_blank=False,
                           value=a.mountpoint if a else ""),
                    Select(FILESYSTEMS, id=f"fs-{safe}", allow_blank=False, value=fs_default),
                    Checkbox("Formatear", value=a.format if a else False, id=f"fmt-{safe}",
                             tooltip="Borra el contenido de esa partición."),
                    classes="part-row", name=p.path)
                rows.mount(row)

    def _assignments(self) -> list[PartitionAssignment]:
        result = []
        for row in self.query(".part-row"):
            safe = row.name.replace("/", "_")
            try:
                mp = row.query_one(f"#mp-{safe}", Select).value
                fs = row.query_one(f"#fs-{safe}", Select).value
                fmt = row.query_one(f"#fmt-{safe}", Checkbox).value
            except Exception:  # noqa: BLE001 - fila aún montándose
                continue
            if mp:
                result.append(PartitionAssignment(row.name, mp, fmt, "swap" if mp == "swap" else fs))
        return result

    # --- guardar -------------------------------------------------------------------------------

    def save(self, cfg) -> list[str]:
        d = cfg.disk
        d.mode = self._mode()
        d.device = self.query_one("#disk-device", Select).value or ""
        if d.device is Select.NULL:  # pragma: no cover - según versión de Textual
            d.device = ""
        d.filesystem = self.query_one("#fs", Select).value
        d.swap = "zram" if self.query_one("#zram", Switch).value else "none"
        try:
            d.root_size_gib = max(0, int(self.query_one("#root-size", Input).value or 0))
        except ValueError:
            return ["El tamaño debe ser un número de GiB."]
        d.partitions = self._assignments() if d.mode == "manual" else []
        root_fs = cfg.root_filesystem()
        d.snapshots = self.query_one("#snapshots", Switch).value and root_fs == "btrfs"
        if d.snapshots and cfg.bootloader == "systemd-boot":
            cfg.bootloader = "grub"
        errors = []
        if d.mode != "manual":
            disk = self.state.hw.disk(d.device)
            if disk is None:
                errors.append("Elige un disco.")
            elif d.mode == "auto" and disk.size < 20 * GIB:
                errors.append("Ese disco es demasiado pequeño (mínimo 20 GiB).")
            elif d.mode == "alongside":
                if disk.esp is None:
                    errors.append("Ese disco no tiene partición EFI de otro sistema: usa el modo manual.")
                if disk.largest_free_bytes < 20 * GIB:
                    errors.append(f"Solo hay {human_size(disk.largest_free_bytes)} libres. Reduce antes "
                                  "la partición del otro sistema desde ese sistema.")
        else:
            errors += [e for e in cfg.validate(self.state.hw.uefi)
                       if "partición" in e or "montaje" in e]
            if not errors and any(a.format and a.mountpoint in ("/efi", "/boot") for a in d.partitions):
                self.app.notify("Vas a formatear la partición EFI: se borrará el arranque de otros "
                                "sistemas que haya en el equipo.", severity="warning", timeout=10)
        return errors
