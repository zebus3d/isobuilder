from __future__ import annotations

from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from rich.console import Group
from rich.table import Table
from rich.text import Text
from textual.widgets import Collapsible, Input, RadioButton, RadioSet, Select, Static, Switch

from ..backend import distro
from ..backend import partedit as pe
from ..backend.config import PartitionAssignment
from ..backend.hardware import GIB, human_size
from .base import StepPanel, field_label
from .diskbar import picture
from .partedit import USE_COLOR, PartitionEditor


def partition_guide() -> Group:
    """Mini guía para quien no ha particionado nunca: los esquemas de siempre, con tamaños."""
    efi, home, swap, grey = USE_COLOR["/efi"], USE_COLOR["/home"], USE_COLOR["swap"], "#8a8a8a"
    root = "#7aa2f7"
    parts: list = []

    def section(title: str, rows: list[tuple[str, str, str]]) -> None:
        if parts:
            parts.append(Text("\n"))      # más aire entre secciones que entre entradas
        parts.append(Text(title, style="bold underline"))
        t = Table.grid(padding=(0, 2))
        t.add_column(no_wrap=True, min_width=22)
        t.add_column()
        for i, (color, name, text) in enumerate(rows):
            if i:
                t.add_row("", "")          # una línea de aire entre entradas: no se mezclan
            t.add_row(Text.assemble(("■ ", color), (name, "bold")), Text(text))
        parts.append(t)

    section("Lo mínimo", [
        (efi, "EFI  /efi", "1 GiB, FAT32. Solo en equipos UEFI (casi todos los de después de "
                           "2012). Si ya hay Windows, usa la suya sin formatear."),
        (root, "Sistema  /", "Al menos 30 GiB; mejor 60 GiB o más. btrfs (con snapshots) o ext4.")])
    section("Clásica, con tus archivos aparte", [
        (efi, "EFI  /efi", "1 GiB."),
        (root, "Sistema  /", "60–100 GiB."),
        (home, "Tus archivos  /home", "El resto. Así puedes reinstalar el sistema sin perder tus "
                                      "documentos: al reinstalar, úsala sin formatear.")])
    section("Sustituir otra distro y conservar tu /home", [
        (efi, "EFI  /efi", "La que ya tienes, sin formatear."),
        (root, "Sistema  /", "La del sistema viejo: se formatea."),
        (home, "Tus archivos  /home", "La tuya, sin formatear, con el mismo nombre de usuario que "
                                      "tenías. Si la home es un subvolumen de la partición del "
                                      "sistema (btrfs), cópiala antes: al formatearla se borra.")])
    section("Hacer sitio junto a Windows u otro Linux", [
        (grey, "Encoger…", "Elige su partición y pulsa «Encoger…»: se queda más pequeña, con sus "
                           "datos, y lo que le quites queda libre detrás para Linux. Funciona con "
                           "ntfs (Windows), ext4 y btrfs."),
        (grey, "Por qué es seguro", "Solo se mueve el FINAL de la partición: el principio y los "
                                    "datos no cambian de sitio. Lo arriesgado es mover el "
                                    "principio (hay que copiarlo todo) y eso no se hace. Aun así, "
                                    "haz copia de lo importante."),
        (grey, "Windows", "Apágalo del todo antes (sin «inicio rápido» ni hibernar) y déjale "
                          "20–30 GiB libres. Al volver a arrancar hará un chkdsk: es normal.")])
    section("Notas", [
        (swap, "Swap", "No hace falta: se usa swap comprimida en memoria (zram). Crea una del "
                       "tamaño de tu RAM solo si quieres hibernar."),
        (grey, "BIOS antiguo", "Si el equipo no es UEFI, en vez de EFI hace falta una «Arranque "
                               "BIOS» de 1 MiB."),
        (grey, "Con btrfs", "/home ya va en su propio subvolumen: la partición aparte es opcional. "
                            "«Rellenar automáticamente» hace el esquema mínimo.")])
    return Group(*parts)


MODES = [("auto", "Usar el disco entero (borra todo lo que tenga)"),
         ("alongside", "Instalar junto a otro sistema (Windows u otro Linux), en el espacio libre"),
         ("manual", "Manual: elijo yo las particiones (crear, borrar, usar las que ya hay)")]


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
            with Collapsible(title="Guía rápida: cómo se suele particionar", id="part-guide"):
                yield Static(partition_guide(), id="part-guide-text")
            yield Static("Elige una fila y usa los botones (o Intro). Hace falta una partición para "
                         "el sistema (/) y, en equipos UEFI, una EFI. Nada se aplica hasta el final.",
                         classes="step-help")
            yield PartitionEditor(id="editor")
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
        self.query_one("#root-size", Input).value = str(d.root_size_gib)
        self.query_one("#fs", Select).value = d.filesystem
        self.query_one("#snapshots", Switch).value = d.snapshots
        self.query_one("#zram", Switch).value = d.swap == "zram"
        self.query_one(PartitionEditor).load(d, d.device or (self._suggested_disk() if options else ""))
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
        self.query_one("#disk-fs .field-label").display = mode != "manual"
        is_btrfs = mode == "manual" and any(
            a.mountpoint == "/" and a.filesystem == "btrfs" for a in self._assignments()) \
            or mode != "manual" and self.query_one("#fs", Select).value == "btrfs"
        snap = self.query_one("#snapshots", Switch)
        snap.disabled = not is_btrfs
        # Void (v1): sin snapper; el interruptor ni se enseña.
        has_snap = distro.has_snapshots(self.state.cfg.base)
        snap.display = has_snap
        snap.parent.display = has_snap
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
                        "Haz sitio en el modo manual: elige la partición del otro sistema y "
                        "pulsa «Encoger…» (conserva sus datos).")
            warn.display = True

    def on_radio_set_changed(self, _event) -> None:
        self._refresh()

    def on_select_changed(self, event: Select.Changed) -> None:
        if event.select.id in ("disk-device", "fs"):
            self.query_one(PartitionEditor).d.filesystem = self.query_one("#fs", Select).value
            self._refresh()

    def on_partition_editor_changed(self, _event) -> None:
        self._refresh()

    def _assignments(self) -> list[PartitionAssignment]:
        return [a for a in self.query_one(PartitionEditor).d.partitions if a.mountpoint != "biosboot"]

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
        if d.mode == "manual":
            self.query_one(PartitionEditor).export(d)
        else:
            d.partitions, d.wipe, d.delete, d.create = [], [], [], []
        root_fs = cfg.root_filesystem()
        root_kept = d.mode == "manual" and any(a.mountpoint == "/" and not a.format for a in d.partitions)
        d.snapshots = (self.query_one("#snapshots", Switch).value and root_fs == "btrfs" and not root_kept
                       and distro.has_snapshots(cfg.base))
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
                    errors.append(f"Solo hay {human_size(disk.largest_free_bytes)} libres. Haz sitio "
                                  "en el modo manual con «Encoger…» sobre la partición del otro sistema.")
        else:
            errors += [e for e in cfg.validate(self.state.hw.uefi)
                       if "partición" in e or "montaje" in e]
            root = next((a for a in d.partitions if a.mountpoint == "/"), None)
            boot_disk = next((dk for dk in self.state.hw.disks
                              if root and (any(p.path == root.path for p in dk.partitions)
                                           or any(n.path == root.path and n.device == dk.path
                                                  for n in d.create))), None)
            if not self.state.hw.uefi and boot_disk and pe.needs_bios_boot(boot_disk, d) \
                    and not pe.has_bios_boot(boot_disk, d):
                errors.append("Este equipo arranca en modo BIOS y el disco es GPT: falta una "
                              "partición «Arranque BIOS» de 1 MiB («Rellenar automáticamente» la crea).")
            if not errors and any(a.format and a.mountpoint in ("/efi", "/boot") for a in d.partitions):
                self.app.notify("Vas a formatear la partición EFI: se borrará el arranque de otros "
                                "sistemas que haya en el equipo.", severity="warning", timeout=10)
        return errors
