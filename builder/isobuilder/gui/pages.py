"""Las páginas de la ventana. Cada una carga del proyecto (`load`) y lo actualiza (`store`)."""

from __future__ import annotations

import shutil
import subprocess
import threading
from pathlib import Path

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import (QCheckBox, QFormLayout, QHBoxLayout, QLineEdit, QListWidget,
                               QPlainTextEdit, QProgressBar, QRadioButton, QScrollArea,
                               QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from isoinstall.backend import sysdata
from isoinstall.backend.catalog import BUILTIN_FILE, Catalog, CatalogItem, Category, load_catalog
from isoinstall.backend.desktop import load_profiles

from ..core.build import BuildOptions, build
from ..core.plasma import capture_plasma
from ..core.project import PKG_RE, Project
from ..core.runner import BuildError, Event, Runner
from ..core.tomlwrite import save_catalog
from .widgets import (FormDialog, ListEditor, button, combo, combo_value, label, set_combo)


class Page(QScrollArea):
    TITLE = ""
    HELP = ""

    def __init__(self) -> None:
        super().__init__()
        self.setWidgetResizable(True)
        self.setFrameShape(QScrollArea.NoFrame)
        inner = QWidget()
        inner.setObjectName("Page")
        self.body = QVBoxLayout(inner)
        self.body.setContentsMargins(28, 22, 28, 22)
        self.body.setSpacing(10)
        self.body.addWidget(label(self.TITLE, "PageTitle"))
        if self.HELP:
            self.body.addWidget(label(self.HELP, "Help"))
        self.setWidget(inner)
        self.project: Project | None = None

    def load(self, project: Project) -> None:
        self.project = project

    def store(self, project: Project) -> None:
        """Pasa lo editado al proyecto (antes de guardar o construir)."""


# --- Proyecto ----------------------------------------------------------------------------------


class ProjectPage(Page):
    TITLE = "Proyecto"
    HELP = "Nombre de la distro y valores con los que arranca el instalador."

    def __init__(self) -> None:
        super().__init__()
        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignRight)
        self.name = QLineEdit()
        self.name.setToolTip("Nombre visible: menú de arranque, instalador, GRUB.")
        self.id = QLineEdit()
        self.id.setToolTip("Identificador en minúsculas: nombre de la ISO, del repo local y de\n"
                           "los paquetes propios (p. ej. «midistro-plasma-config»).")
        self.version = QLineEdit()
        self.version.setPlaceholderText("vacío = fecha del día")
        self.version.setToolTip("Versión de la ISO. Vacío: AAAA.MM.DD del día en que se construye.")
        self.publisher = QLineEdit()
        self.publisher.setToolTip("Autor o web, se guarda en los metadatos de la ISO.")
        locales = [(loc, loc) for loc in sysdata.locales()]
        xkb = [(f"{d} ({c})", c) for c, d in sysdata.xkb_layouts()]
        self.locale = combo(locales, "Idioma del sistema instalado por defecto.")
        self.xkb = combo(xkb, "Teclado del escritorio por defecto (y del instalador en la ISO).")
        self.keymap = combo([(k, k) for k in sysdata.console_keymaps()],
                            "Teclado de la consola (TTY) por defecto.")
        self.timezone = combo([(z, z) for z in sysdata.timezones()], "Zona horaria por defecto.")
        self.country = combo([(c or "Todo el mundo", c) for c in sysdata.COUNTRIES],
                             "País de los servidores de descarga por defecto.")
        self.desktop = combo([], "Escritorio marcado por defecto en el instalador.")
        self.shell = combo([("zsh", "zsh"), ("bash", "bash"), ("fish", "fish")], "Shell del usuario.")
        self.kernel = combo([("linux", "linux"), ("linux-lts", "linux-lts"), ("linux-zen", "linux-zen")],
                            "Kernel por defecto.")
        self.color = QLineEdit()
        self.color.setToolTip("Color principal del instalador, en #RRGGBB.")
        for text, w in [("Nombre", self.name), ("Identificador", self.id), ("Versión", self.version),
                        ("Autor", self.publisher), ("Idioma", self.locale), ("Teclado", self.xkb),
                        ("Teclado de consola", self.keymap), ("Zona horaria", self.timezone),
                        ("País de descargas", self.country), ("Escritorio", self.desktop),
                        ("Shell", self.shell), ("Kernel", self.kernel), ("Color del instalador", self.color)]:
            form.addRow(text, w)
        self.body.addLayout(form)
        self.body.addStretch(1)

    def load(self, p: Project) -> None:
        super().load(p)
        d = p.installer_defaults
        self.name.setText(p.name)
        self.id.setText(p.id)
        self.version.setText(p.version)
        self.publisher.setText(p.publisher)
        set_combo(self.locale, d.get("locale", "es_ES.UTF-8"))
        set_combo(self.xkb, d.get("xkb_layout", p.live_xkb_layout))
        set_combo(self.keymap, d.get("keymap", p.live_keymap))
        set_combo(self.timezone, d.get("timezone", "Europe/Madrid"))
        set_combo(self.country, d.get("mirror_country", ""))
        self.desktop.clear()
        if p.plasma_capture:
            self.desktop.addItem(p.plasma_profile_name or f"{p.name} Plasma", f"{p.id}-plasma")
        for pid, prof in load_profiles().items():
            self.desktop.addItem(prof.name, pid)
        set_combo(self.desktop, d.get("desktop", "plasma"))
        set_combo(self.shell, d.get("shell", "zsh"))
        set_combo(self.kernel, d.get("kernel", "linux"))
        self.color.setText(p.installer_theme.get("primary", "#7aa2f7"))

    def store(self, p: Project) -> None:
        p.name, p.id = self.name.text().strip(), self.id.text().strip()
        p.version, p.publisher = self.version.text().strip(), self.publisher.text().strip()
        xkb, keymap = combo_value(self.xkb), combo_value(self.keymap)
        p.live_xkb_layout, p.live_keymap = xkb, keymap
        p.installer_defaults.update({
            "locale": combo_value(self.locale), "xkb_layout": xkb, "keymap": keymap,
            "timezone": combo_value(self.timezone), "mirror_country": combo_value(self.country),
            "desktop": combo_value(self.desktop), "shell": combo_value(self.shell),
            "kernel": combo_value(self.kernel)})
        if self.color.text().strip():
            p.installer_theme["primary"] = self.color.text().strip()


# --- Paquetes ------------------------------------------------------------------------------------


class PackagesPage(Page):
    TITLE = "Paquetes"
    HELP = ("Lo que el usuario elige al instalar está en «Software». Aquí va lo que se compila de "
            "AUR para el repo local y lo extra del entorno live.")

    def __init__(self) -> None:
        super().__init__()
        valid = lambda name: bool(PKG_RE.match(name))  # noqa: E731
        self.body.addWidget(label("Paquetes de AUR", "Section"))
        self.body.addWidget(label("Se compilan con makepkg y viajan en la ISO. Los programas del "
                                  "catálogo marcados como AUR (Brave) se añaden solos. Si hay algo de AUR, se "
                                  "añade yay para poder actualizarlo.", "Help"))
        self.aur = ListEditor("nombre-del-paquete …", "Paquetes de AUR que se compilan para el repo local.", valid)
        self.aur.setMinimumHeight(180)
        self.body.addWidget(self.aur)
        self.nvidia = QCheckBox("Incluir drivers NVIDIA para gráficas antiguas (580xx y 470xx)")
        self.nvidia.setToolTip("Las GTX 9xx/10xx (580xx) y GTX 6xx/7xx (470xx) solo tienen driver\n"
                               "privativo en AUR. Sin esto, esas gráficas usarán nouveau.")
        self.body.addWidget(self.nvidia)
        self.body.addWidget(label("Paquetes extra del entorno live", "Section"))
        self.live = ListEditor("htop …", "Solo para la ISO live (herramientas de rescate, etc.).", valid)
        self.live.setMinimumHeight(150)
        self.body.addWidget(self.live)
        self.body.addStretch(1)

    def load(self, p: Project) -> None:
        super().load(p)
        self.aur.set_values(p.aur_packages)
        self.live.set_values(p.live_packages)
        self.nvidia.setChecked(p.nvidia_legacy)

    def store(self, p: Project) -> None:
        p.aur_packages = self.aur.values()
        p.live_packages = self.live.values()
        p.nvidia_legacy = self.nvidia.isChecked()


# --- Software (catálogo) -------------------------------------------------------------------------


class SoftwarePage(Page):
    TITLE = "Software"
    HELP = ("El catálogo que el usuario verá al instalar. Marca lo que quieres que venga elegido "
            "de serie; el usuario puede quitarlo o añadir más.")

    def __init__(self) -> None:
        super().__init__()
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Programa", "Paquetes", "Descripción"])
        self.tree.setToolTip("Casilla marcada = viene elegido de serie.\nDoble clic para editar.")
        self.tree.setColumnWidth(0, 220)
        self.tree.setColumnWidth(1, 240)
        self.tree.setMinimumHeight(420)
        self.tree.itemDoubleClicked.connect(self._edit)
        self.body.addWidget(self.tree, 1)
        row = QHBoxLayout()
        row.addWidget(button("Añadir programa", "Añade un programa a la categoría seleccionada.",
                             slot=self._add_item))
        row.addWidget(button("Añadir categoría", "Crea una categoría nueva.", slot=self._add_category))
        row.addWidget(button("Quitar", "Quita el programa o la categoría seleccionada.", slot=self._remove))
        row.addStretch(1)
        self.body.addLayout(row)
        self.catalog = Catalog()

    def _path(self) -> Path:
        p = self.project
        if not p.catalog_file:
            p.catalog_file = "catalog.toml"
        return p.catalog_path()

    def load(self, p: Project) -> None:
        super().load(p)
        path = p.catalog_path()
        self.catalog = load_catalog(path if path and path.is_file() else BUILTIN_FILE)
        self._fill()

    def _fill(self) -> None:
        self.tree.clear()
        for cat in self.catalog.categories:
            top = QTreeWidgetItem([cat.name])
            top.setData(0, Qt.UserRole, ("cat", cat.id))
            top.setFlags(top.flags() & ~Qt.ItemIsUserCheckable)
            for it in cat.items:
                child = QTreeWidgetItem([it.name + ("  (AUR)" if it.aur else ""), " ".join(it.packages),
                                         it.description])
                child.setData(0, Qt.UserRole, ("item", it.id))
                child.setFlags(child.flags() | Qt.ItemIsUserCheckable)
                child.setCheckState(0, Qt.Checked if it.default else Qt.Unchecked)
                child.setToolTip(0, f"id: {it.id}\nservicios: {', '.join(it.services) or '—'}")
                top.addChild(child)
            self.tree.addTopLevelItem(top)
            top.setExpanded(True)

    def store(self, p: Project) -> None:
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            for j in range(top.childCount()):
                child = top.child(j)
                item = self.catalog.item(child.data(0, Qt.UserRole)[1])
                if item:
                    item.default = child.checkState(0) == Qt.Checked
        if self.project:
            save_catalog(self.catalog, self._path())

    def _selected_category(self) -> Category | None:
        cur = self.tree.currentItem()
        if cur is None:
            return self.catalog.categories[0] if self.catalog.categories else None
        if cur.parent():
            cur = cur.parent()
        cid = cur.data(0, Qt.UserRole)[1]
        return next((c for c in self.catalog.categories if c.id == cid), None)

    def _item_dialog(self, item: CatalogItem | None) -> dict | None:
        fields = [("name", "Nombre", item.name if item else "", "Nombre visible en el instalador."),
                  ("packages", "Paquetes (separados por espacios)", " ".join(item.packages) if item else "",
                   "Nombres exactos de los paquetes."),
                  ("description", "Descripción", item.description if item else "", "Una línea."),
                  ("services", "Servicios a activar (opcional)", " ".join(item.services) if item else "",
                   "Unidades de systemd que se habilitan si se elige."),
                  ("aur", "¿Es de AUR? (sí/no)", "sí" if item and item.aur else "no",
                   "Si es de AUR, el builder lo compila y lo mete en el repo local.")]
        dlg = FormDialog(self, "Programa del catálogo", fields)
        if not dlg.exec():
            return None
        v = dlg.values()
        pkgs = v["packages"].split()
        if not v["name"] or not pkgs or not all(PKG_RE.match(x) for x in pkgs):
            return None
        return {"name": v["name"], "packages": pkgs, "description": v["description"],
                "services": v["services"].split(), "aur": v["aur"].lower().startswith(("s", "y"))}

    def _add_item(self) -> None:
        cat = self._selected_category()
        if cat is None:
            return
        data = self._item_dialog(None)
        if data:
            base = data["packages"][0]
            new_id, n = base, 2
            while self.catalog.item(new_id):
                new_id, n = f"{base}-{n}", n + 1
            cat.items.append(CatalogItem(id=new_id, default=True, **data))
            self._fill()

    def _edit(self, tree_item: QTreeWidgetItem, _col: int) -> None:
        kind, ident = tree_item.data(0, Qt.UserRole)
        if kind != "item":
            return
        item = self.catalog.item(ident)
        data = self._item_dialog(item)
        if data:
            for k, v in data.items():
                setattr(item, k, v)
            self._fill()

    def _add_category(self) -> None:
        dlg = FormDialog(self, "Categoría nueva", [("name", "Nombre", "", "Ej.: Ciencia")])
        if dlg.exec() and dlg.values()["name"]:
            name = dlg.values()["name"]
            cid = "".join(c for c in name.lower() if c.isalnum()) or "cat"
            self.catalog.categories.append(Category(id=cid, name=name))
            self._fill()

    def _remove(self) -> None:
        cur = self.tree.currentItem()
        if cur is None:
            return
        kind, ident = cur.data(0, Qt.UserRole)
        if kind == "cat":
            self.catalog.categories = [c for c in self.catalog.categories if c.id != ident]
        else:
            for c in self.catalog.categories:
                c.items = [i for i in c.items if i.id != ident]
        self._fill()


# --- Plasma --------------------------------------------------------------------------------------


class PlasmaPage(Page):
    TITLE = "Tu Plasma"
    HELP = ("Copia tu configuración de Plasma (paneles, tema, colores, atajos, fondos…) para que "
            "sea el escritorio por defecto de la distro. Nunca se copian contraseñas, carteras ni cuentas.")

    def __init__(self) -> None:
        super().__init__()
        self.enabled = QCheckBox("Ofrecer mi Plasma como escritorio en el instalador")
        self.enabled.setToolTip("Añade un escritorio «<nombre> Plasma» con tu configuración\n"
                                "para los usuarios nuevos del sistema instalado.")
        self.body.addWidget(self.enabled)
        self.profile_name = QLineEdit()
        self.profile_name.setToolTip("Cómo aparece en la lista de escritorios del instalador.")
        self.body.addWidget(label("Nombre en el instalador", "Section"))
        self.body.addWidget(self.profile_name)
        self.capture_btn = button("Capturar mi Plasma ahora", "Copia tu configuración actual al proyecto\n"
                                  "(carpeta plasma/). Repite cuando cambies algo.", "Primary", self._capture)
        self.body.addWidget(self.capture_btn, 0, Qt.AlignLeft)
        self.status = label("", "Help")
        self.body.addWidget(self.status)
        self.files = QListWidget()
        self.files.setToolTip("Ficheros capturados (relativos a la carpeta personal).")
        self.files.setMinimumHeight(260)
        self.body.addWidget(self.files, 1)

    def load(self, p: Project) -> None:
        super().load(p)
        self.enabled.setChecked(p.plasma_capture)
        self.profile_name.setText(p.plasma_profile_name or f"{p.name} Plasma")
        self._show_existing()

    def _show_existing(self) -> None:
        skel = self.project.plasma_dir / "skel"
        self.files.clear()
        if skel.is_dir():
            files = sorted(str(f.relative_to(skel)) for f in skel.rglob("*") if f.is_file())
            self.files.addItems(files)
            self.status.setText(f"Capturado: {len(files)} ficheros en {self.project.plasma_dir}")
        else:
            self.status.setText("Todavía no se ha capturado. Sin captura se usa el Plasma de serie.")

    def _capture(self) -> None:
        report = capture_plasma(Path.home(), self.project.plasma_dir, self.project.id)
        self._show_existing()
        self.status.setText(report.summary())

    def store(self, p: Project) -> None:
        p.plasma_capture = self.enabled.isChecked()
        p.plasma_profile_name = self.profile_name.text().strip()


# --- Construir -----------------------------------------------------------------------------------


class _BuildBridge(QObject):
    event = Signal(object)
    finished = Signal(str, str)      # ruta de la ISO (o ""), error (o "")


class BuildPage(Page):
    TITLE = "Construir"
    HELP = ("Genera la ISO. La primera vez tarda (compila AUR y descarga paquetes); después se "
            "reutiliza lo compilado. Pedirá tu contraseña para la parte que necesita root.")

    def __init__(self, before_build) -> None:
        super().__init__()
        self.before_build = before_build
        self.skip_aur = QCheckBox("Sin AUR (más rápido, para probar: sin Brave ni NVIDIA antiguos)")
        self.skip_aur.setToolTip("Omite la compilación de paquetes de AUR.")
        self.body.addWidget(self.skip_aur)
        row = QHBoxLayout()
        self.build_btn = button("Construir ISO", "Genera la ISO completa en la carpeta out/ del proyecto.",
                                "Primary", lambda: self._start(False))
        self.dry_btn = button("Simular", "Muestra los pasos y comandos sin ejecutar nada.",
                              slot=lambda: self._start(True))
        self.cancel_btn = button("Cancelar", "Detiene la construcción en curso.", "Danger", self._cancel)
        self.cancel_btn.setEnabled(False)
        for b in (self.build_btn, self.dry_btn, self.cancel_btn):
            row.addWidget(b)
        row.addStretch(1)
        self.body.addLayout(row)
        self.progress = QProgressBar()
        self.progress.setVisible(False)
        self.body.addWidget(self.progress)
        self.step = label("", "Section")
        self.body.addWidget(self.step)
        self.log = QPlainTextEdit()
        self.log.setObjectName("Log")
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(20000)
        self.log.setMinimumHeight(380)
        self.log.setToolTip("Salida completa. También queda en work/build.log del proyecto.")
        self.body.addWidget(self.log, 1)
        self.result = label("")
        self.body.addWidget(self.result)
        self.bridge = _BuildBridge()
        self.bridge.event.connect(self._on_event)
        self.bridge.finished.connect(self._on_finished)
        self.runner: Runner | None = None

    def _start(self, dry: bool) -> None:
        if not self.before_build():
            return
        self.log.clear()
        self.result.setText("")
        self.progress.setVisible(True)
        self.progress.setValue(0)
        self.build_btn.setEnabled(False)
        self.dry_btn.setEnabled(False)
        self.cancel_btn.setEnabled(True)
        project = self.project
        opts = BuildOptions(dry_run=dry, skip_aur=self.skip_aur.isChecked())
        self.runner = Runner(self.bridge.event.emit, dry_run=dry, interactive=False,
                             log_path=project.work_dir / "build.log")

        def work() -> None:
            try:
                iso = build(project, opts=opts, runner=self.runner)
                self.bridge.finished.emit(str(iso or ""), "")
            except (BuildError, OSError) as exc:
                self.bridge.finished.emit("", str(exc))
        threading.Thread(target=work, daemon=True).start()

    def _on_event(self, ev: Event) -> None:
        if ev.kind == "step":
            self.progress.setMaximum(ev.total)
            self.progress.setValue(ev.index)
            self.step.setText(f"{ev.index + 1}/{ev.total} · {ev.text}")
            self.log.appendPlainText(f"\n== {ev.text}")
        elif ev.kind == "command":
            self.log.appendPlainText(f"$ {ev.text}")
        elif ev.kind in ("line", "done"):
            self.log.appendPlainText(ev.text)

    def _on_finished(self, iso: str, error: str) -> None:
        self.build_btn.setEnabled(True)
        self.dry_btn.setEnabled(True)
        self.cancel_btn.setEnabled(False)
        if error:
            self.result.setObjectName("Error")
            self.result.setText(f"Ha fallado: {error}")
        else:
            self.progress.setValue(self.progress.maximum())
            self.result.setObjectName("Ok")
            self.result.setText(f"ISO lista: {iso}" if iso else "Terminado.")
        self.result.style().unpolish(self.result)
        self.result.style().polish(self.result)

    def _cancel(self) -> None:
        if self.runner:
            self.runner.cancel()


# --- Probar --------------------------------------------------------------------------------------


class TestPage(Page):
    TITLE = "Probar"
    HELP = ("Arranca la ISO en una máquina virtual (QEMU) con un disco de prueba, o abre el "
            "instalador en modo demostración sin ISO. Nunca se toca tu disco real.")

    def __init__(self) -> None:
        super().__init__()
        self.iso = combo([], "ISO generada (carpeta out/ del proyecto).")
        self.body.addWidget(label("ISO", "Section"))
        self.body.addWidget(self.iso)
        self.uefi = QRadioButton("UEFI")
        self.uefi.setChecked(True)
        self.uefi.setToolTip("Firmware moderno (OVMF). Lo habitual en equipos actuales.")
        self.bios = QRadioButton("BIOS")
        self.bios.setToolTip("Arranque antiguo (SeaBIOS), para probar equipos viejos.")
        self.gl = QCheckBox("Gráfica acelerada (virtio-gl)")
        self.gl.setChecked(True)
        self.gl.setToolTip("Desmárcalo para comprobar el respaldo sin OpenGL (foot o consola).")
        row = QHBoxLayout()
        for w in (self.uefi, self.bios, self.gl):
            row.addWidget(w)
        row.addStretch(1)
        self.body.addLayout(row)
        row2 = QHBoxLayout()
        row2.addWidget(button("Arrancar en QEMU", "Abre la ISO en una máquina virtual con un disco\n"
                              "de prueba de 40 GiB (work/test.qcow2).", "Primary", self._run_vm))
        row2.addWidget(button("Disco de prueba nuevo", "Borra el disco virtual para instalar desde cero.",
                              slot=self._reset_disk))
        row2.addWidget(button("Instalador en modo demo", "Abre el instalador en una terminal con\n"
                              "hardware simulado. No toca nada.", slot=self._demo))
        row2.addStretch(1)
        self.body.addLayout(row2)
        self.status = label("", "Help")
        self.body.addWidget(self.status)
        self.body.addStretch(1)

    def load(self, p: Project) -> None:
        super().load(p)
        self.iso.clear()
        for iso in sorted(p.out_dir.glob("*.iso"), key=lambda f: f.stat().st_mtime, reverse=True):
            self.iso.addItem(iso.name, str(iso))

    def _disk(self) -> Path:
        return self.project.work_dir / "test.qcow2"

    def _reset_disk(self) -> None:
        self._disk().unlink(missing_ok=True)
        self.status.setText("Disco de prueba borrado; se creará uno nuevo al arrancar.")

    def _run_vm(self) -> None:
        from ..cli import vm_command
        iso = self.iso.currentData()
        if not iso:
            self.status.setText("No hay ISO todavía: constrúyela primero.")
            return
        disk = self._disk()
        disk.parent.mkdir(parents=True, exist_ok=True)
        if not disk.exists():
            subprocess.run(["qemu-img", "create", "-f", "qcow2", str(disk), "40G"], check=False)
        cmd = vm_command(Path(iso), disk, self.bios.isChecked(), self.gl.isChecked())
        subprocess.Popen(cmd, start_new_session=True)
        self.status.setText("$ " + " ".join(cmd))

    def _demo(self) -> None:
        import sys
        cmd = [sys.executable, "-m", "isoinstall", "--demo"]
        for term, args in (("kitty", []), ("konsole", ["-e"]), ("foot", []), ("xterm", ["-e"])):
            if shutil.which(term):
                subprocess.Popen([term, *args, *cmd], start_new_session=True)
                self.status.setText(f"Abierto en {term}.")
                return
        self.status.setText("No se encontró ninguna terminal (kitty, konsole, foot, xterm).")
