"""Editor de particiones visual: barra de colores a escala, tabla y botones según lo elegido.

Todo lo que se hace aquí se apunta (backend/partedit.py) y no toca el disco hasta instalar; el
resumen lo enseña antes de pedir la confirmación.
"""

from __future__ import annotations

import subprocess

from rich.table import Table
from rich.text import Text
from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.message import Message
from textual.screen import ModalScreen
from textual.widgets import Button, DataTable, Input, Select, Static, Switch

from ..keys import hotkey
from ..backend import partedit as pe
from ..backend import resize, subvol
from ..backend.config import DiskConfig, PartitionAssignment
from ..backend.hardware import GIB, MIB, Disk, detect_disks, human_size
from ..backend.labels import default_label, label_error, normalize
from .diskbar import FREE, STYLE, columns, describe, kind_of

# Color de cada uso en las particiones nuevas o asignadas; el sistema (/) lleva el del tema.
USE_COLOR = {"/efi": STYLE["efi"], "/boot": STYLE["efi"], "swap": STYLE["swap"], "/home": "#6fa3a0",
             "/var": "#9a8f6a", "biosboot": STYLE["other"]}
FS_NAMES = {"btrfs": "btrfs (recomendado)", "ext4": "ext4", "xfs": "xfs", "vfat": "FAT32"}


def region_color(r: pe.Region, primary: str) -> str:
    if r.kind == "free":
        return STYLE[FREE]
    if r.assignment is not None:
        mp = r.assignment.mountpoint
        return primary if mp == "/" else USE_COLOR.get(mp, STYLE["linux"])
    if r.kind == "new":
        return STYLE["other"]
    return STYLE[kind_of(r.part)]


def region_name(r: pe.Region, disk: Disk) -> str:
    if r.kind == "free":
        return "Libre"
    if r.kind == "new":
        return "Nueva"
    return describe(r.part, disk)


class PartitionDialog(ModalScreen):
    """Crear una partición en un hueco, o decir para qué se usa una que ya existe."""

    BINDINGS = [Binding("escape", "dismiss_none", "Cancelar", key_display="Esc"),
                hotkey("Cancelar", "dismiss_none", show=False)]

    def __init__(self, region: pe.Region, disk: Disk, default_fs: str,
                 subvols: list[str] | None = None) -> None:
        super().__init__()
        self.target, self.target_disk, self.default_fs = region, disk, default_fs
        self.subvols = subvols or []        # los que tiene ahora, si es btrfs
        self.use, self.want_format = "", False

    def compose(self) -> ComposeResult:
        r = self.target
        new = r.kind == "free"
        a = r.assignment
        with Vertical(id="pd-box"):
            if new:
                title = f"Nueva partición en el espacio libre ({human_size(r.size)})"
            else:
                title = f"{r.path} · {human_size(r.size)} · {region_name(r, self.target_disk)}"
            yield Static(title, classes="dialog-title")
            if new:
                yield Static("Tamaño (GiB)", classes="field-label")
                yield Input(placeholder=f"Vacío = todo el hueco ({r.size / GIB:.1f} GiB)",
                            id="pd-size", type="number",
                            tooltip="Cuánto ocupa. Si lo dejas vacío, usa todo el espacio libre.")
            yield Static("Para qué", classes="field-label")
            options = [(label, value) for value, label in pe.PURPOSES]
            if not new:
                options.insert(0, ("No usarla (se queda como está)", ""))
            yield Select(options, id="pd-use", allow_blank=False,
                         value=a.mountpoint if a else ("/" if new else ""),
                         tooltip="Sistema (/): donde va el sistema; es la única obligatoria.\n"
                                 "Tus archivos (/home): tus documentos, aparte del sistema.\n"
                                 "Arranque EFI: hace falta una en equipos UEFI (puede ser la de "
                                 "Windows).\nSwap: memoria de intercambio en disco.")
            with Vertical(id="pd-fs-box"):
                yield Static("Sistema de ficheros", classes="field-label")
                yield Select([(FS_NAMES[f], f) for f in pe.FILESYSTEMS], id="pd-fs", allow_blank=False,
                             tooltip="btrfs permite snapshots para volver atrás tras una mala "
                                     "actualización. ext4 es el clásico y sencillo.")
            with Horizontal(classes="row", id="pd-format-row"):
                yield Switch(value=a.format if a else False, id="pd-format",
                             tooltip="Borra todo lo que tenga esa partición y la deja nueva.")
                yield Static("Formatear (borra lo que tenga)", id="pd-format-label",
                             classes="switch-label")
            with Vertical(id="pd-subvol-box"):
                yield Static("Subvolumen", classes="field-label")
                yield Select([("Ninguno (la partición entera)", ""), *((s, s) for s in self.subvols)],
                             id="pd-subvol", allow_blank=False, value="",
                             tooltip="Muchas distros con btrfs guardan la home en un subvolumen "
                                     "(@home o home):\nhay que montar ese para ver tus archivos.")
            with Vertical(id="pd-label-box"):
                yield Static("Etiqueta (opcional)", classes="field-label")
                yield Input(id="pd-label",
                            tooltip="El nombre con el que verás la partición en Dolphin o GParted.\n"
                                    "Cambiarla no borra nada.")
            yield Static("", id="pd-note", classes="step-help")
            with Horizontal(id="pd-buttons"):
                yield Static("", classes="spacer")
                yield Button("Cancelar", id="pd-cancel")
                yield Button("Aceptar", id="pd-ok", variant="primary")

    def on_mount(self) -> None:
        self.query_one("#pd-format-row").display = self.target.kind == "part"
        a = self.target.assignment
        self._use_changed(a.mountpoint if a else self.query_one("#pd-use", Select).value, a)

    def _use_changed(self, use: str, a: PartitionAssignment | None = None) -> None:
        """Propone lo sensato para ese uso (o lo que ya estaba elegido, `a`)."""
        self.use = use
        part = self.target.part
        if a is not None:
            fs, fmt = a.filesystem, a.format
        elif part is not None:
            fs, fmt = pe.propose(part, use, self.default_fs)
        else:
            fs, fmt = "vfat" if use == "/boot" else self.default_fs, True
        # Lo que quiere la persona: si un formato obligado deja de serlo, se vuelve a esto.
        self.want_format = fmt and not (a is None and part is not None and use != "/"
                                        and pe.must_format(part, use, fs))
        select = self.query_one("#pd-fs", Select)
        options = pe.filesystems_for(use)
        if options:
            with self.prevent(Select.Changed):
                select.set_options([(FS_NAMES[o], o) for o in options])
                select.value = fs if fs in options else options[0]
        label = a.label if a else "" if fmt or part is None else part.label
        self.query_one("#pd-label", Input).value = label
        if self.subvols:
            with self.prevent(Select.Changed):
                self.query_one("#pd-subvol", Select).value = \
                    a.subvol if a and not a.format else subvol.pick(use, self.subvols)
        self._sync()

    def _fs(self) -> str:
        return pe.FS_FOR.get(self.use) or str(self.query_one("#pd-fs", Select).value)

    def _sync(self) -> None:
        use, part = self.use, self.target.part
        fs = self._fs()
        fmt = self.query_one("#pd-format", Switch)
        forced = part is not None and pe.must_format(part, use, fs)
        with self.prevent(Switch.Changed):
            fmt.value = bool(use) and (forced or self.want_format)
        fmt.disabled = forced or use in ("", "biosboot")
        formats = part is None or fmt.value
        self.query_one("#pd-fs-box").display = bool(pe.filesystems_for(use))
        self.query_one("#pd-label-box").display = use not in ("", "biosboot")
        self.query_one("#pd-label", Input).placeholder = (
            f"Vacío = {default_label(use, fs)}" if formats else "Sin etiqueta: escribe una si quieres")
        self.query_one("#pd-subvol-box").display = \
            bool(self.subvols) and use not in ("", "/") and fs == "btrfs" and not formats
        self.query_one("#pd-note", Static).update(self._note(fs, forced, formats))

    def _note(self, fs: str, forced: bool, formats: bool) -> str:
        use, part = self.use, self.target.part
        if part is None or not use:
            return ""
        current = (part.fstype or "").lower()
        notes = []
        if use == "/" and formats:
            home = subvol.pick("/home", self.subvols)
            if home:
                notes.append(f"[b $error]¡Ojo! Tu home está dentro de esta partición (subvolumen {home}): "
                             "al formatearla se borran tus archivos. Cópialos antes a otro disco.[/]")
            else:
                notes.append("Se borra el sistema que haya en esta partición.")
        elif use == "/":
            notes.append("[b $error]Sin formatear se instala encima de lo que ya hay, y con otra distro "
                         "dentro lo normal es que falle. Formatéala, salvo que esté vacía.[/]")
        elif forced:
            notes.append(f"[b $warning]Ahora tiene {current or 'nada reconocible'}: para usarla como {fs} "
                         "hay que formatearla y se pierde lo que tenga.[/]")
        elif formats and use == "/home":
            notes.append("[b $error]Se borrarán todos los archivos de esta partición.[/]")
        elif use == "/home":
            notes.append("Tus archivos se conservan. Usa el mismo nombre de usuario que tenías para "
                         "encontrarlos en tu carpeta.")
        if use == "/efi" and not formats:
            notes.append("Si es la EFI de Windows, déjala sin formatear: así los dos sistemas arrancan."
                         if part.is_esp else "No está marcada como EFI: se marcará al instalar, sin "
                                             "tocar sus datos.")
        return "\n".join(notes)

    @on(Select.Changed, "#pd-use")
    def _use_selected(self, event: Select.Changed) -> None:
        if event.value != self.use:
            self._use_changed(str(event.value))

    @on(Select.Changed, "#pd-fs")
    def _fs_selected(self) -> None:
        self._sync()

    @on(Switch.Changed, "#pd-format")
    def _format_switched(self, event: Switch.Changed) -> None:
        self.want_format = event.value
        self._sync()

    def action_dismiss_none(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed, "#pd-cancel")
    def _cancel(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed, "#pd-ok")
    def _ok(self) -> None:
        size = 0.0
        if self.target.kind == "free":
            raw = self.query_one("#pd-size", Input).value.strip().replace(",", ".")
            try:
                size = float(raw) if raw else 0.0
            except ValueError:
                self.query_one("#pd-note", Static).update("[b $error]El tamaño debe ser un número.[/]")
                return
            if size < 0 or size * GIB > self.target.size + MIB:
                self.query_one("#pd-note", Static).update(
                    f"[b $error]Como mucho caben {self.target.size / GIB:.1f} GiB.[/]")
                return
        label = normalize(self._fs(), self.query_one("#pd-label", Input).value)
        current = self.target.part.label if self.target.part else ""
        if self.use in ("", "biosboot"):
            label = ""
        elif label != current and (error := label_error(self._fs(), label)):
            self.query_one("#pd-note", Static).update(f"[b $error]{error}[/]")
            return
        self.dismiss({"size": int(size * GIB), "use": self.use, "fs": self._fs(), "label": label,
                      "format": self.query_one("#pd-format", Switch).value,
                      "subvol": self.query_one("#pd-subvol", Select).value})


class ShrinkDialog(ModalScreen):
    """Encoger una partición que ya existe: explica el caso seguro y pide el tamaño nuevo."""

    BINDINGS = [Binding("escape", "dismiss_none", "Cancelar", key_display="Esc"),
                hotkey("Cancelar", "dismiss_none", show=False)]

    def __init__(self, region: pe.Region, disk: Disk, info: resize.Probe, max_bytes: int) -> None:
        super().__init__()
        self.target, self.target_disk, self.info, self.max_bytes = region, disk, info, max_bytes

    def compose(self) -> ComposeResult:
        r, info = self.target, self.info
        top = min(self.max_bytes, info.size) - resize.MIN_FREED
        now = r.size if r.shrink else info.size
        with Vertical(id="pd-box"):
            yield Static(f"Encoger {r.path} · {info.filesystem} · {human_size(info.size)}",
                         classes="dialog-title")
            yield Static(resize.SAFE_CASE, classes="step-help")
            if info.filesystem == "ntfs":
                yield Static(resize.NTFS_NOTE, classes="step-help")
            yield Static(f"Ocupado: unos {human_size(info.used)}. Se puede dejar entre "
                         f"{info.minimum / GIB:.1f} y {top / GIB:.1f} GiB (el mínimo ya lleva "
                         "margen para que siga funcionando).", classes="step-help")
            yield Static("Tamaño nuevo (GiB)", classes="field-label")
            yield Input(f"{now / GIB:.1f}" if r.shrink else "", id="sd-size", type="number",
                        placeholder=f"Entre {info.minimum / GIB:.1f} y {top / GIB:.1f}",
                        tooltip="Lo que se queda la partición. Lo que le quites queda libre "
                                "detrás de ella, para Linux.")
            yield Static("", id="sd-note", classes="step-help")
            with Horizontal(id="pd-buttons"):
                if r.shrink:
                    yield Button("No encogerla", id="sd-undo",
                                 tooltip="Deja la partición del tamaño que tiene ahora.")
                yield Static("", classes="spacer")
                yield Button("Cancelar", id="sd-cancel")
                yield Button("Encoger", id="sd-ok", variant="primary")

    def on_mount(self) -> None:
        self._update()

    def _value(self) -> float | None:
        raw = self.query_one("#sd-size", Input).value.strip().replace(",", ".")
        try:
            return float(raw) if raw else None
        except ValueError:
            return None

    @on(Input.Changed, "#sd-size")
    def _update(self) -> None:
        v = self._value()
        note = ""
        if v is not None:
            freed = self.info.size - v * GIB
            note = f"Quedarán libres unos {human_size(max(0, int(freed)))} detrás de ella."
        self.query_one("#sd-note", Static).update(note)

    def action_dismiss_none(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed, "#sd-cancel")
    def _cancel(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed, "#sd-undo")
    def _undo(self) -> None:
        self.dismiss({"size": self.info.size})

    @on(Button.Pressed, "#sd-ok")
    def _ok(self) -> None:
        v = self._value()
        top = min(self.max_bytes, self.info.size) - resize.MIN_FREED
        size = resize.round_up_mib(int(v * GIB)) if v is not None else 0
        if v is None or size < self.info.minimum or size > top:
            self.query_one("#sd-note", Static).update(
                f"[b $error]Pon un tamaño entre {self.info.minimum / GIB:.1f} y {top / GIB:.1f} GiB.[/]")
            return
        self.dismiss({"size": size})


class PartitionEditor(Vertical):
    """El editor dentro del paso Disco (modo manual)."""

    BINDINGS = [Binding("delete", "delete", "Borrar partición", show=False)]

    class Changed(Message):
        """Algo cambió: el paso vuelve a mirar si la raíz es btrfs, etc."""

    def __init__(self, **kw) -> None:
        super().__init__(**kw)
        self.d = DiskConfig()
        self.rows: list[pe.Region] = []
        self.selected: pe.Region | None = None

    def compose(self) -> ComposeResult:
        yield Static("Disco", classes="field-label")
        yield Select([], id="pe-disk", allow_blank=True, prompt="Elige un disco",
                     tooltip="El disco que estás editando.")
        yield Static("", id="pe-bar", classes="card")
        table = DataTable(id="pe-table", cursor_type="row", zebra_stripes=False)
        table.add_columns(" ", "Partición", "Tamaño", "Ahora", "Se usará como")
        yield table
        with Horizontal(classes="row", id="pe-actions"):
            yield Button("Nueva partición", id="pe-new",
                         tooltip="Crea una partición en el espacio libre elegido.")
            yield Button("Usar como…", id="pe-use",
                         tooltip="Elige para qué se usa la partición: sistema, tus archivos, EFI…")
            yield Button("Encoger…", id="pe-shrink",
                         tooltip="Hace sitio para Linux encogiendo una partición que ya existe "
                                 "(Windows u otro Linux)\nsin perder sus datos: solo se mueve su "
                                 "final. ntfs, ext4 y btrfs.")
            yield Button("Borrar", id="pe-del",
                         tooltip="Borra la partición elegida (al instalar). Tecla Supr.")
            yield Static("", classes="spacer")
            yield Button("cfdisk (avanzado)", id="pe-cfdisk",
                         tooltip="Abre cfdisk para particionar a mano; los cambios se aplican "
                                 "en el acto. Al salir se vuelve a leer el disco.")
        with Horizontal(classes="row", id="pe-actions2"):
            yield Button("Vaciar disco", id="pe-wipe",
                         tooltip="Tabla de particiones nueva: al instalar se borra TODO el disco.")
            yield Button("Deshacer cambios", id="pe-reset",
                         tooltip="Olvida todo lo que has cambiado en este disco.")
            yield Static("", classes="spacer")
            yield Button("Rellenar automáticamente", id="pe-auto", variant="primary",
                         tooltip="Crea en el hueco libre más grande lo necesario para instalar:\n"
                                 "la EFI (o usa la que ya haya) y el sistema con el resto.")
        yield Static("", id="pe-msg", classes="step-help")

    # --- datos ----------------------------------------------------------------------------------

    @property
    def hw(self):
        return self.app.hw

    def load(self, d: DiskConfig, device: str) -> None:
        self.d = DiskConfig(partitions=list(d.partitions), wipe=list(d.wipe), delete=list(d.delete),
                            create=list(d.create), shrink=list(d.shrink), filesystem=d.filesystem)
        options = [(disk.describe(), disk.path) for disk in self.hw.disks]
        sel = self.query_one("#pe-disk", Select)
        sel.set_options(options)
        paths = [p for _, p in options]
        touched = [n.device for n in self.d.create] + [s.device for s in self.d.shrink] + self.d.wipe
        pick = next((p for p in touched if p in paths), device if device in paths else
                    (paths[0] if paths else None))
        if pick:
            sel.value = pick
        self.refresh_view()

    def export(self, d: DiskConfig) -> None:
        d.partitions, d.wipe, d.delete, d.create = (list(self.d.partitions), list(self.d.wipe),
                                                    list(self.d.delete), list(self.d.create))
        d.shrink = list(self.d.shrink)

    @property
    def disk(self) -> Disk | None:
        value = self.query_one("#pe-disk", Select).value
        return self.hw.disk(value) if isinstance(value, str) else None

    # --- dibujo ---------------------------------------------------------------------------------

    def refresh_view(self, keep: str = "") -> None:
        disk = self.disk
        table = self.query_one("#pe-table", DataTable)
        keep = keep or (self.selected.key if self.selected else "")
        table.clear()
        self.rows = pe.regions(disk, self.d) if disk else []
        primary = self.app.current_theme.primary
        for r in self.rows:
            color = region_color(r, primary)
            a = r.assignment
            if r.kind == "free":
                use = Text("—", style="dim")
            elif a is None:
                use = Text("sin usar" if r.kind == "new" else "no se toca", style="dim")
            elif a.mountpoint == "biosboot":
                use = Text("arranque BIOS", style="bold")
            else:
                how = "formatear" if a.format else "conservar datos"
                use = Text.assemble((a.mountpoint, "bold"), (f"\u00a0\u00a0{a.filesystem} · {how}", "dim"),
                                    (f" · «{a.label}»" if a.label else "", "dim"))
            now = ""
            if r.kind == "part":
                name = "EFI" if r.part.is_esp else region_name(r, disk)
                fs = r.part.fstype
                now = name + (f" · {fs}" if fs and fs.lower() not in name.lower() else "")
                if r.shrink:
                    was = human_size(r.part.size * disk.sector_size)
                    now = Text.assemble(now, (f" · se encoge (era {was})", "italic"))
            elif r.kind == "new":
                now = Text("nueva", style="italic")
            table.add_row(Text("■", style=color), r.path or Text("Espacio libre", style="dim"),
                          Text(human_size(r.size), justify="right"), now, use, key=r.key)
        index = next((i for i, r in enumerate(self.rows) if r.key == keep), None)
        if index is None and self.rows:
            # Por defecto, el hueco libre más grande: lo normal es querer instalar ahí.
            frees = [i for i, r in enumerate(self.rows) if r.kind == "free"]
            index = max(frees, key=lambda i: self.rows[i].size) if frees else 0
        if index is not None:
            table.move_cursor(row=index)
            self.selected = self.rows[index]
        self._draw_bar()
        self._buttons()

    def _draw_bar(self) -> None:
        disk = self.disk
        box = self.query_one("#pe-bar", Static)
        if not disk or not self.rows:
            box.update("")
            return
        width = max(30, min(88, (self.content_size.width or 90) - 8))
        primary = self.app.current_theme.primary
        cols = columns([r.size for r in self.rows], width)
        line, mark = Text(), Text()
        for r, n in zip(self.rows, cols):
            line.append("█" * n, style=region_color(r, primary))
            chosen = self.selected is not None and r.key == self.selected.key
            mark.append(("▔" if chosen else " ") * n, style=primary)
        head = Text.assemble((disk.model or disk.path, "bold"), "  ",
                             (f"{disk.path} · {human_size(disk.size)} · "
                              f"{'tabla nueva (se vacía)' if disk.path in self.d.wipe else (disk.table or 'sin tabla').upper()}",
                              "dim"))
        t = Table.grid()
        t.add_row(head)
        t.add_row("")
        t.add_row(line)
        t.add_row(mark)
        box.update(t)

    def _buttons(self) -> None:
        r, disk = self.selected, self.disk
        can_edit = bool(disk) and pe.editable(disk, self.d)
        self.query_one("#pe-new", Button).disabled = not (r and r.kind == "free" and can_edit)
        self.query_one("#pe-use", Button).disabled = not (r and r.kind != "free")
        self.query_one("#pe-shrink", Button).disabled = not (r and r.kind == "part" and can_edit)
        delete = self.query_one("#pe-del", Button)
        delete.disabled = not (r and r.kind != "free" and can_edit)
        delete.label = "Quitar" if r and r.kind == "new" else "Borrar"
        self.query_one("#pe-reset", Button).disabled = not disk or not self._touched(disk)
        msg = ""
        if disk and not can_edit:
            msg = ("Este disco usa MBR: puedes usar sus particiones tal cual, o «Vaciar disco» "
                   "para empezar de cero con una tabla GPT.")
        self.query_one("#pe-msg", Static).update(msg)

    def _touched(self, disk: Disk) -> bool:
        paths = {p.path for p in disk.partitions}
        return disk.path in self.d.wipe or any(n.device == disk.path for n in self.d.create) or \
            any(s.device == disk.path for s in self.d.shrink) or \
            any(p in paths for p in self.d.delete) or any(a.path in paths for a in self.d.partitions)

    def _changed(self, keep: str = "", msg: str = "") -> None:
        self.refresh_view(keep)
        if msg:
            self.query_one("#pe-msg", Static).update(msg)
        self.post_message(self.Changed())

    def on_resize(self) -> None:
        self._draw_bar()

    # --- eventos --------------------------------------------------------------------------------

    @on(Select.Changed, "#pe-disk")
    def _disk_changed(self, event: Select.Changed) -> None:
        event.stop()
        self.selected = None
        self.refresh_view()

    @on(DataTable.RowHighlighted, "#pe-table")
    def _highlight(self, event: DataTable.RowHighlighted) -> None:
        if 0 <= event.cursor_row < len(self.rows):
            self.selected = self.rows[event.cursor_row]
            self._draw_bar()
            self._buttons()

    @on(DataTable.RowSelected, "#pe-table")
    def _select(self, event: DataTable.RowSelected) -> None:
        r = self.selected
        if r is None:
            return
        if r.kind == "free":
            if not self.query_one("#pe-new", Button).disabled:
                self.open_dialog()
        else:
            self.open_dialog()

    def action_delete(self) -> None:
        if not self.query_one("#pe-del", Button).disabled:
            self._delete()

    @on(Button.Pressed)
    def _pressed(self, event: Button.Pressed) -> None:
        bid, disk = event.button.id, self.disk
        if not (bid or "").startswith("pe-") or disk is None:
            return
        event.stop()
        if bid in ("pe-new", "pe-use"):
            self.open_dialog()
        elif bid == "pe-del":
            self._delete()
        elif bid == "pe-shrink":
            self._shrink()
        elif bid == "pe-auto":
            msg = pe.suggest(disk, self.d, self.hw.uefi, self.d.filesystem or "btrfs", self.hw.disks)
            if msg.startswith("!"):
                self.app.notify(msg[1:], severity="warning")
                return
            root = next((a.path for a in self.d.partitions if a.mountpoint == "/"), "")
            self._changed(root, msg)
        elif bid == "pe-wipe":
            pe.wipe(disk, self.d)
            self.selected = None
            self._changed("", f"{disk.path} quedará vacío al instalar (se borra todo lo que tiene). "
                              "«Deshacer cambios» lo anula.")
        elif bid == "pe-reset":
            pe.reset(disk, self.d)
            self._changed("", "Cambios deshechos: el disco se queda como está.")
        elif bid == "pe-cfdisk":
            self._cfdisk(disk)

    def _delete(self) -> None:
        r = self.selected
        if r is None or r.kind == "free":
            return
        pe.remove(r, self.d)
        what = "Ya no se crea" if r.kind == "new" else "Se borrará al instalar"
        self.selected = None
        self._changed(f"free:{r.device}:{r.start}", f"{what}: {r.path}.")

    def open_dialog(self) -> None:
        r, disk = self.selected, self.disk
        if r is None or disk is None:
            return
        if r.part is not None and (r.part.fstype or "").lower() == "btrfs" \
                and not getattr(self.app, "dry_run", False):
            self._read_subvolumes(r, disk)      # hay que montarla un momento: en un hilo
        else:
            self._open_dialog(r, disk, [])

    @work(thread=True, exclusive=True, group="subvolumes")
    def _read_subvolumes(self, r: pe.Region, disk: Disk) -> None:
        self.app.call_from_thread(self._open_dialog, r, disk, subvol.list_subvolumes(r.part.path))

    def _open_dialog(self, r: pe.Region, disk: Disk, subvols: list[str]) -> None:
        if isinstance(self.app.screen, ModalScreen):
            return                              # Intro dos veces seguidas: ya está abierto

        def done(result: dict | None) -> None:
            if not result:
                return
            if r.kind == "free":
                new = pe.create(disk, r, result["size"], result["use"], result["fs"], self.d,
                                result["label"])
                self._changed(new.path)
            else:
                pe.assign(r.path, result["use"], result["fs"], result["format"], self.d,
                          result["label"], result["subvol"])
                self._changed(r.path)

        self.app.push_screen(PartitionDialog(r, disk, self.d.filesystem or "btrfs", subvols), done)

    def _shrink(self) -> None:
        r, disk = self.selected, self.disk
        if r is None or disk is None or r.kind != "part":
            return
        if why := resize.why_not(r.part):
            self.app.notify(why, title="No se puede encoger", severity="warning", timeout=8)
            return
        self.query_one("#pe-msg", Static).update(f"Mirando cuánto se puede encoger {r.path}…")
        self._probe(r, disk)

    @work(thread=True, exclusive=True, group="shrink-probe")
    def _probe(self, r: pe.Region, disk: Disk) -> None:
        if getattr(self.app, "dry_run", False):
            # Modo prueba: no se leen los discos de verdad; un mínimo inventado (40 %).
            size = r.part.size * disk.sector_size
            used = size * 4 // 10
            info = resize.Probe(True, (r.part.fstype or "").lower(), size,
                                resize.round_up_mib(used + resize.margin(r.part.fstype, used)), used)
            if info.minimum > size - resize.MIN_FREED:
                info = resize.Probe(False, info.filesystem, size, why="Es demasiado pequeña.")
        else:
            info = resize.probe(r.part, disk.sector_size)
        self.app.call_from_thread(self._probed, r, disk, info)

    def _probed(self, r: pe.Region, disk: Disk, info: resize.Probe) -> None:
        self.query_one("#pe-msg", Static).update("")
        if not info.ok:
            self.app.notify(info.why, title=f"No se puede encoger {r.path}", severity="warning",
                            timeout=12)
            return
        max_bytes = (pe.shrink_max_end(disk, r, self.d) - r.start + 1) * disk.sector_size

        def done(result: dict | None) -> None:
            if not result:
                return
            try:
                s = pe.shrink(disk, r, result["size"], info.filesystem, self.d)
            except ValueError as exc:
                self.app.notify(str(exc), severity="warning")
                return
            if s is None:
                self._changed(r.path, f"{r.path} se queda como está.")
            else:
                freed = human_size((s.old_end - s.end) * disk.sector_size)
                self._changed(f"free:{disk.path}:{(s.end + 1 + pe.ALIGN - 1) // pe.ALIGN * pe.ALIGN}",
                              f"{r.path} se encogerá al instalar: quedan {freed} libres. Elige el "
                              "hueco y pulsa «Nueva partición» o «Rellenar automáticamente».")

        self.app.push_screen(ShrinkDialog(r, disk, info, max_bytes), done)

    def _cfdisk(self, disk: Disk) -> None:
        if getattr(self.app, "dry_run", False):
            self.app.notify("En modo prueba no se abre cfdisk.", severity="warning")
            return
        pe.reset(disk, self.d)
        with self.app.suspend():
            subprocess.run(["cfdisk", disk.path])
        self.app.hw.disks = detect_disks()
        self._changed("", "Disco leído de nuevo tras cfdisk.")
