"""Los pasos del asistente. Cada página carga del proyecto (`load`), lo actualiza (`store`) y
dice si su paso está hecho (`is_done`). Todo el texto está pensado para quien nunca ha hecho
una ISO: qué es cada cosa y qué hacer, sin jerga."""

from __future__ import annotations

import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import (QApplication, QCheckBox, QDialog, QDialogButtonBox, QFileDialog,
                               QFormLayout,
                               QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
                               QMessageBox, QPlainTextEdit, QProgressBar, QScrollArea, QTreeWidget,
                               QTreeWidgetItem, QVBoxLayout, QWidget)

from isoinstall.backend import sysdata
from isoinstall.backend.catalog import BUILTIN_FILE, Catalog, CatalogItem, Category, load_catalog
from isoinstall.backend.desktop import load_profiles

from ..core import hostinfo, localrepo, readiness
from ..core.build import STEPS, BuildOptions, build
from ..core.plasma import capture_plasma
from ..core.project import ID_RE, PKG_RE, Project, make_id
from ..core.runner import BuildError, Event, Runner
from ..core.tomlwrite import save_catalog
from .widgets import (CheckRow, Collapsible, HelpCard, ListEditor, big_button, button, combo,
                      combo_value, elide_label, label, set_combo)

FRIENDLY_STEPS = {
    "Comprobar": "Comprobar que todo está listo",
    "Paquetes de AUR": "Compilar los programas que no están en Arch (Brave…)",
    "Paquetes propios": "Preparar el instalador y tu escritorio",
    "Repo local": "Juntar todos los paquetes",
    "Perfil de archiso": "Preparar la configuración de la ISO",
    "Construir la ISO": "Fabricar la ISO (lo que más tarda)",
    "Suma de comprobación": "Calcular su huella para poder verificarla",
}

USB_HELP = (
    "1. Instala «KDE ISO Image Writer» desde Discover (o el paquete isoimagewriter).\n"
    "2. Ábrelo, elige tu ISO y el USB.\n"
    "3. Pulsa «Escribir». Tarda unos minutos.\n\n"
    "¡Ojo! Se borra todo lo que haya en el USB. Usa uno vacío o del que tengas copia.\n"
    "Después, arranca el otro ordenador desde ese USB (suele ser F12, F8 o Esc al encenderlo).")


class _Task(QObject):
    """Ejecuta algo en un hilo y avisa al terminar por señal (los hilos nunca tocan widgets)."""

    finished = Signal(object, str)      # resultado, error

    def run(self, fn) -> None:
        def work() -> None:
            try:
                self.finished.emit(fn(), "")
            except Exception as exc:  # noqa: BLE001  - se muestra al usuario
                self.finished.emit(None, str(exc))
        threading.Thread(target=work, daemon=True).start()


def install_packages(pkgs: list[str]) -> None:
    """Instala paquetes con la ventana de contraseña del sistema (pkexec)."""
    res = subprocess.run(["pkexec", "pacman", "-S", "--needed", "--noconfirm", *pkgs],
                         capture_output=True, text=True)
    if res.returncode != 0:
        msg = (res.stderr or res.stdout).strip().splitlines()
        raise RuntimeError(msg[-1] if msg else "Se canceló o no se pudo instalar.")


def open_path(path: Path) -> None:
    QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))


class Page(QScrollArea):
    TITLE = ""                  # título de la página
    NAV = ""                    # nombre corto en la barra lateral
    HELP_TITLE = "¿Qué hago aquí?"
    HELP = ""
    OWN_PRIMARY = False         # la página tiene su propio botón principal (el «Siguiente» va discreto)

    def __init__(self) -> None:
        super().__init__()
        self.setWidgetResizable(True)
        self.setFrameShape(QScrollArea.NoFrame)
        inner = QWidget()
        inner.setObjectName("Page")
        self.body = QVBoxLayout(inner)
        self.body.setContentsMargins(32, 24, 32, 24)
        self.body.setSpacing(12)
        self.body.addWidget(label(self.TITLE, "PageTitle"))
        if self.HELP:
            self.body.addWidget(HelpCard(self.HELP_TITLE, self.HELP))
        self.setWidget(inner)
        self.project: Project | None = None
        self.go_to = None            # lo pone la ventana: go_to(clase de página)

    def load(self, project: Project) -> None:
        self.project = project

    def store(self, project: Project) -> None:
        """Pasa lo editado al proyecto (antes de guardar o construir)."""

    def is_done(self, project: Project) -> bool:
        return False


def _field(text: str) -> QLabel:
    return label(text, "FieldLabel", wrap=False)


# --- 1. Tu distro --------------------------------------------------------------------------------


class ProjectPage(Page):
    TITLE = "Tu distro"
    NAV = "Tu distro"
    HELP = ("Ponle nombre y elige con qué idioma, teclado y hora viene configurada. Es solo lo que "
            "viene puesto: quien la instale podrá cambiarlo en el instalador.")

    def __init__(self) -> None:
        super().__init__()
        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)
        form.setVerticalSpacing(10)
        self.name = QLineEdit()
        self.name.setPlaceholderText("Por ejemplo: Zebus OS")
        self.name.setToolTip("El nombre que se verá al arrancar la ISO, en el instalador y en el\n"
                             "menú de arranque del sistema instalado.")
        self.name.textEdited.connect(self._name_edited)
        self.id_hint = label("", "Help")
        locales = [(loc, loc) for loc in sysdata.locales()]
        xkb = [(f"{d} ({c})", c) for c, d in sysdata.xkb_layouts()]
        self.locale = combo(locales, "Idioma del sistema que se instala (menús, fechas, números).")
        self.xkb = combo(xkb, "Distribución del teclado (dónde está cada tecla).")
        self.timezone = combo([(z, z) for z in sysdata.timezones()], "Zona horaria: para que la hora salga bien.")
        self.desktop = combo([], "El escritorio que viene marcado en el instalador.\n"
                                 "«Tu Plasma» es el tuyo, copiado en el paso 3.")
        form.addRow(_field("Nombre"), self.name)
        form.addRow("", self.id_hint)
        form.addRow(_field("Idioma"), self.locale)
        form.addRow(_field("Teclado"), self.xkb)
        form.addRow(_field("Zona horaria"), self.timezone)
        form.addRow(_field("Escritorio"), self.desktop)
        self.live_desktop = QCheckBox("Modo live con escritorio Plasma")
        self.live_desktop.setToolTip(
            "Añade al menú de arranque de la ISO «live con escritorio»: Plasma con el instalador\n"
            "en una ventana. Sirve para, antes de instalar, montar tu disco en Dolphin, usar GParted\n"
            "o renombrar tu carpeta personal para reinstalar con el mismo usuario sin heredar su configuración.\n"
            "La entrada de siempre (el instalador a pantalla completa) sigue siendo la primera.\n"
            "La ISO ocupa varios cientos de MB más.")
        form.addRow(_field("Al arrancar la ISO"), self.live_desktop)
        self.body.addLayout(form)
        row = QHBoxLayout()
        row.addWidget(button("Usar los de este ordenador",
                             "Copia el idioma, la zona horaria y el país de descargas que tienes\n"
                             "ahora en este ordenador. El teclado no se toca (español de España).", slot=self._use_host))
        row.addStretch(1)
        self.body.addLayout(row)

        adv = Collapsible("Opciones avanzadas", "Cosas que casi nunca hace falta tocar.")
        aform = QFormLayout()
        aform.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.id = QLineEdit()
        self.id.setToolTip("Nombre interno en minúsculas y sin espacios. Se usa en el nombre del\n"
                           "archivo de la ISO y de los paquetes. Se rellena solo con el nombre.")
        self.version = QLineEdit()
        self.version.setPlaceholderText("vacío = la fecha del día")
        self.version.setToolTip("Versión de la ISO. Si lo dejas vacío, se usa la fecha (AAAA.MM.DD).")
        self.publisher = QLineEdit()
        self.publisher.setToolTip("Tu nombre o tu web. Se guarda dentro de la ISO.")
        self.keymap = combo([(k, k) for k in sysdata.console_keymaps()],
                            "Teclado de la consola de texto (la pantalla negra sin escritorio).")
        self.country = combo([(c or "Todo el mundo", c) for c in sysdata.COUNTRIES],
                             "De qué país se descargan los paquetes al instalar.\n"
                             "«Todo el mundo» busca los servidores más rápidos.")
        self.shell = combo([("bash (el de siempre)", "bash"), ("zsh", "zsh"), ("fish", "fish")],
                           "El intérprete de la terminal del usuario. Con Starship (en Programas)\n"
                           "se ve igual de bonito en cualquiera de los tres.")
        self.kernel = combo([("linux (el normal)", "linux"), ("linux-lts (más conservador)", "linux-lts"),
                             ("linux-zen (para escritorio y juegos)", "linux-zen")],
                            "Qué núcleo Linux viene marcado.")
        self.color = QLineEdit()
        self.color.setToolTip("Color principal del instalador, en formato #RRGGBB.")
        for text, w in [("Nombre interno", self.id), ("Versión", self.version), ("Autor", self.publisher),
                        ("Teclado de consola", self.keymap), ("País de descargas", self.country),
                        ("Terminal", self.shell), ("Núcleo", self.kernel),
                        ("Color del instalador", self.color)]:
            aform.addRow(text, w)
        adv.body.addLayout(aform)
        self.body.addWidget(adv)
        self.body.addStretch(1)
        self._last_name = ""

    def _name_edited(self, text: str) -> None:
        # El nombre interno sigue al nombre mientras no lo hayas cambiado a mano.
        if self.id.text() in ("", make_id(self._last_name)):
            self.id.setText(make_id(text))
        self._last_name = text
        self._show_id()

    def _show_id(self) -> None:
        self.id_hint.setText(f"La ISO se llamará {self.id.text() or '…'}-<fecha>-x86_64.iso")

    def _use_host(self) -> None:
        h = hostinfo.detect()
        for c, v in ((self.locale, h.locale), (self.timezone, h.timezone), (self.country, h.mirror_country)):
            set_combo(c, v)

    def load(self, p: Project) -> None:
        super().load(p)
        d = p.installer_defaults
        self.name.setText(p.name)
        self._last_name = p.name
        self.id.setText(p.id)
        self._show_id()
        self.version.setText(p.version)
        self.publisher.setText(p.publisher)
        set_combo(self.locale, d.get("locale", "es_ES.UTF-8"))
        set_combo(self.xkb, d.get("xkb_layout", p.live_xkb_layout))
        set_combo(self.keymap, d.get("keymap", p.live_keymap))
        set_combo(self.timezone, d.get("timezone", "Europe/Madrid"))
        set_combo(self.country, d.get("mirror_country", ""))
        self.desktop.clear()
        if p.plasma_capture:
            self.desktop.addItem(f"Tu Plasma ({p.plasma_profile_name or p.name + ' Plasma'})",
                                 f"{p.id}-plasma")
        for pid, prof in load_profiles().items():
            self.desktop.addItem(prof.name, pid)
        set_combo(self.desktop, d.get("desktop", "plasma").replace("{id}", p.id))
        self.live_desktop.setChecked(p.live_desktop)
        set_combo(self.shell, d.get("shell", "bash"))
        set_combo(self.kernel, d.get("kernel", "linux"))
        self.color.setText(p.installer_theme.get("primary", "#7aa2f7"))

    def store(self, p: Project) -> None:
        old_id = p.id
        p.name = self.name.text().strip()
        p.id = self.id.text().strip()
        p.version, p.publisher = self.version.text().strip(), self.publisher.text().strip()
        xkb, keymap = combo_value(self.xkb), combo_value(self.keymap)
        p.live_xkb_layout, p.live_keymap = xkb, keymap
        p.live_desktop = self.live_desktop.isChecked()
        desktop = combo_value(self.desktop) or "plasma"
        if desktop == f"{old_id}-plasma":
            desktop = f"{p.id}-plasma"
        p.installer_defaults.update({
            "locale": combo_value(self.locale), "xkb_layout": xkb, "keymap": keymap,
            "timezone": combo_value(self.timezone), "mirror_country": combo_value(self.country),
            "desktop": desktop, "shell": combo_value(self.shell), "kernel": combo_value(self.kernel)})
        if self.color.text().strip():
            p.installer_theme["primary"] = self.color.text().strip()

    def is_done(self, p: Project) -> bool:
        return bool(p.name.strip()) and bool(ID_RE.match(p.id))


# --- 2. Programas --------------------------------------------------------------------------------


class ProgramDialog(QDialog):
    """Añadir o editar un programa del catálogo. Comprueba que el paquete existe (Arch o AUR)."""

    def __init__(self, parent, item: CatalogItem | None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Programa")
        self.setMinimumWidth(520)
        lay = QVBoxLayout(self)
        lay.addWidget(label("Escribe el nombre del paquete tal como está en Arch o en AUR, o el "
                            "id de la app en Flathub. Lo compruebo antes de añadirlo.", "Help"))
        self.name = QLineEdit(item.name if item else "")
        self.name.setPlaceholderText("Por ejemplo: GIMP")
        self.name.setToolTip("Cómo se verá en la lista del instalador.")
        self.pkgs = QLineEdit(" ".join(item.packages) if item else "")
        self.pkgs.setPlaceholderText("Por ejemplo: gimp")
        self.pkgs.setToolTip("Nombre exacto del paquete. Si son varios, sepáralos con espacios.\n"
                             "Puedes buscarlos en archlinux.org/packages o aur.archlinux.org.")
        self.flatpak = QLineEdit(" ".join(item.flatpak) if item else "")
        self.flatpak.setPlaceholderText("Por ejemplo: org.gimp.GIMP")
        self.flatpak.setToolTip("Si viene de Flathub en vez de Arch: el id de la app, que sale en\n"
                                "su dirección de flathub.org (flathub.org/apps/org.gimp.GIMP).\n"
                                "Al instalar se añaden Flatpak y Flathub solos.")
        self.desc = QLineEdit(item.description if item else "")
        self.desc.setPlaceholderText("Por ejemplo: Editor de imágenes")
        self.desc.setToolTip("Una frase corta que explique para qué sirve.")
        for text, w in (("Nombre", self.name), ("Paquete(s)", self.pkgs),
                        ("O bien, app de Flathub", self.flatpak), ("Descripción", self.desc)):
            lay.addWidget(_field(text))
            lay.addWidget(w)
        self.status = label("", "Help")
        lay.addWidget(self.status)
        box = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        ok = box.button(QDialogButtonBox.Ok)
        ok.setText("Comprobar y guardar")
        ok.setObjectName("Primary")
        ok.setToolTip("Comprueba que el paquete existe y lo añade a la lista.")
        box.button(QDialogButtonBox.Cancel).setText("Cancelar")
        box.button(QDialogButtonBox.Cancel).setToolTip("Cierra sin cambiar nada.")
        box.accepted.connect(self._check)
        box.rejected.connect(self.reject)
        lay.addWidget(box)
        self.result_data: dict | None = None
        self._services = item.services if item else []

    def _check(self) -> None:
        from ..core.localrepo import FLATPAK_ID, aur_info, in_official_repos, on_flathub
        name, pkgs = self.name.text().strip(), self.pkgs.text().split()
        refs = self.flatpak.text().split()
        if not name or not (pkgs or refs):
            self.status.setText("Falta el nombre, o el paquete o la app de Flathub.")
            return
        bad_ref = [r for r in refs if not FLATPAK_ID.match(r)]
        if bad_ref:
            self.status.setText(f"«{bad_ref[0]}» no parece un id de Flathub (como org.gimp.GIMP).")
            return
        bad = [p for p in pkgs if not PKG_RE.match(p)]
        if bad:
            self.status.setText(f"«{bad[0]}» no es un nombre de paquete válido (minúsculas, sin espacios).")
            return
        self.status.setText("Comprobando…")
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            QApplication.processEvents()
            official = [p for p in pkgs if in_official_repos(p)]
            rest = [p for p in pkgs if p not in official]
            try:
                aur = set(aur_info(rest)) if rest else set()
                missing_refs = [r for r in refs if not on_flathub(r)]
            except Exception:  # noqa: BLE001
                self.status.setText("No he podido consultar AUR o Flathub (¿sin Internet?). "
                                    "Inténtalo de nuevo.")
                return
        finally:
            QApplication.restoreOverrideCursor()
        missing = [p for p in rest if p not in aur]
        if missing:
            self.status.setText(f"No existe ningún paquete «{missing[0]}» ni en Arch ni en AUR. "
                                "Revisa cómo se escribe.")
            return
        if missing_refs:
            self.status.setText(f"Flathub no tiene ninguna app «{missing_refs[0]}». "
                                "Revisa cómo se escribe.")
            return
        self.result_data = {"name": name, "packages": pkgs, "description": self.desc.text().strip(),
                            "services": self._services, "aur": bool(aur), "flatpak": refs}
        self.accept()


class OwnRecipes(QWidget):
    """Tus programas (recetas PKGBUILD), con dos casillas cada uno: «En la ISO» (se compila y va
    dentro) y «Marcado de serie» (sale marcado en el instalador; la última palabra la tiene quien
    instala). Se enseñan todas las recetas de la carpeta elegida, también las que no van, para
    poder hacer la ISO con ellas o sin ellas. Las librerías no salen: entran solas si hacen falta."""

    ISO, DEFAULT, DESC = range(3)       # columnas

    def __init__(self) -> None:
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 12)
        lay.addWidget(label("Tus programas", "Section"))
        lay.addWidget(label(
            "Recetas de paquete de Arch (PKGBUILD) de tus propios programas. Los que marques en "
            "«En la ISO» se compilan al crear la ISO y van dentro; «Marcado de serie» decide si "
            "salen ya marcados en el instalador (quien instala puede cambiarlo). Las librerías que "
            "necesiten se incluyen solas.", "Help"))
        row = QHBoxLayout()
        self.folder_label = elide_label()
        row.addWidget(self.folder_label, 1)
        self.choose_btn = button("Elegir carpeta…", "La carpeta donde tienes tus recetas, una por\n"
                                 "subcarpeta (por ejemplo ~/github/pkgbuilds).", slot=self._choose)
        row.addWidget(self.choose_btn)
        lay.addLayout(row)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["En la ISO", "Marcado de serie", "Para qué sirve"])
        self.tree.setRootIsDecorated(False)
        self.tree.setToolTip("«En la ISO»: el programa se compila y va dentro.\n"
                             "«Marcado de serie»: sale ya marcado en el instalador.")
        self.tree.setColumnWidth(self.ISO, 230)
        self.tree.setColumnWidth(self.DEFAULT, 150)
        self.tree.itemChanged.connect(self._changed)
        lay.addWidget(self.tree)
        self.error = label("", "Error")
        self.error.hide()
        lay.addWidget(self.error)
        self.folder = ""

    @staticmethod
    def _short(path: Path) -> str:
        home = str(Path.home())
        return ("~" + str(path)[len(home):]) if str(path).startswith(home + "/") else str(path)

    def load(self, p: Project) -> None:
        self.folder = p.own_folder
        self._fill(p.own_folder_recipes(), p.own_pkgbuild_dirs(), p.own_not_default_dirs())

    def _fill(self, available: list[Path], chosen: list[Path], not_default: list[Path]) -> None:
        self.tree.blockSignals(True)
        self.tree.clear()
        self.error.hide()
        # Las elegidas que estén fuera de la carpeta (añadidas a mano en distro.toml) también salen.
        for d in dict.fromkeys([*available, *chosen]):
            if localrepo.is_library_recipe(d) or not (d / "PKGBUILD").is_file():
                continue
            title, desc = localrepo.recipe_summary(d)
            item = QTreeWidgetItem([title, "", desc])
            item.setToolTip(self.ISO, str(d))
            item.setToolTip(self.DESC, desc)
            item.setData(self.ISO, Qt.UserRole, self._short(d))
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(self.ISO, Qt.Checked if d in chosen else Qt.Unchecked)
            item.setCheckState(self.DEFAULT, Qt.Unchecked if d in not_default else Qt.Checked)
            self.tree.addTopLevelItem(item)
            self._sync_row(item)
        self.tree.blockSignals(False)
        if self.folder:
            self.folder_label.setText(f"Carpeta: {self.folder}")
        else:
            self.folder_label.setText("¿Tienes programas tuyos? Pulsa «Elegir carpeta…» y elige la "
                                      "carpeta de sus recetas: aquí saldrán todos.")
        # Sin carpeta, el botón es lo único que hay que hacer aquí: que se vea.
        self.choose_btn.setObjectName("" if self.folder else "Primary")
        self.choose_btn.style().unpolish(self.choose_btn)
        self.choose_btn.style().polish(self.choose_btn)
        count = self.tree.topLevelItemCount()
        self.tree.setVisible(count > 0)
        if count:
            # Alta como para verlas todas sin scroll (hasta 10; con más, scroll).
            rows = min(count, 10)
            self.tree.setFixedHeight(self.tree.header().height() + 2 * self.tree.frameWidth() + 8
                                     + self.tree.sizeHintForRow(0) * rows)

    def _sync_row(self, item: QTreeWidgetItem) -> None:
        """«Marcado de serie» solo cuenta si el programa va en la ISO: si no va, se dice en la
        propia columna. (Qt no deja desactivar una sola casilla de la fila sin desactivar la de
        «En la ISO».)"""
        in_iso = item.checkState(self.ISO) == Qt.Checked
        item.setText(self.DEFAULT, "" if in_iso else "(no va en la ISO)")

    def _changed(self, item: QTreeWidgetItem, column: int) -> None:
        if column == self.ISO:
            self.tree.blockSignals(True)
            self._sync_row(item)
            self.tree.blockSignals(False)

    def items(self) -> list[QTreeWidgetItem]:
        return [self.tree.topLevelItem(i) for i in range(self.tree.topLevelItemCount())]

    def set_folder(self, folder: Path) -> bool:
        """Elige la carpeta de recetas y marca todos sus programas (en la ISO y de serie). Si la
        carpeta es una receta suelta, se usa su carpeta madre. False si no hay ninguna receta."""
        if (folder / "PKGBUILD").is_file():
            folder = folder.parent
        found = sorted(d for d in folder.iterdir() if (d / "PKGBUILD").is_file()) \
            if folder.is_dir() else []
        if not found:
            self.error.setText(f"En {folder} no hay ninguna receta (subcarpetas con un PKGBUILD).")
            self.error.show()
            return False
        self.folder = self._short(folder)
        self._fill(found, found, [])
        return True

    def _choose(self) -> None:
        start = str(Path(self.folder).expanduser()) if self.folder else str(Path.home())
        folder = QFileDialog.getExistingDirectory(self, "Carpeta con tus recetas (PKGBUILD)", start)
        if folder:
            self.set_folder(Path(folder))

    def chosen(self) -> list[str]:
        return [it.data(self.ISO, Qt.UserRole) for it in self.items()
                if it.checkState(self.ISO) == Qt.Checked]

    def not_default(self) -> list[str]:
        return [it.data(self.ISO, Qt.UserRole) for it in self.items()
                if it.checkState(self.ISO) == Qt.Checked and it.checkState(self.DEFAULT) != Qt.Checked]

    def store(self, p: Project) -> None:
        p.own_folder = self.folder
        p.own_pkgbuilds = self.chosen()
        p.own_not_default = self.not_default()


class SoftwarePage(Page):
    TITLE = "Programas"
    NAV = "Programas"
    HELP = ("Esta es la lista de programas que verá quien instale tu distro. Marca los que quieres que "
            "vengan elegidos de serie: luego cada persona podrá quitar o añadir los que quiera.")

    def __init__(self) -> None:
        super().__init__()
        self.own = OwnRecipes()
        self.body.addWidget(self.own)
        self.count = label("", "Section")
        self.body.addWidget(self.count)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Programa", "Para qué sirve", "Paquete"])
        self.tree.setToolTip("Casilla marcada = viene elegido de serie.\n"
                             "Doble clic en un programa para cambiarlo.")
        self.tree.setColumnWidth(0, 230)
        self.tree.setColumnWidth(1, 380)
        self.tree.setMinimumHeight(400)
        self.tree.itemDoubleClicked.connect(self._edit)
        self.tree.itemChanged.connect(lambda *_: self._update_count())
        self.body.addWidget(self.tree, 1)
        row = QHBoxLayout()
        row.addWidget(button("Añadir un programa…", "Añade un programa a la categoría seleccionada.\n"
                             "Comprueba que existe antes de añadirlo.", slot=self._add_item))
        row.addWidget(button("Quitar de la lista", "Quita el programa seleccionado de la lista\n"
                             "(no se podrá elegir al instalar).", slot=self._remove))
        row.addStretch(1)
        row.addWidget(button("Volver a la lista recomendada", "Deshace tus cambios y vuelve a la lista\n"
                             "de programas que trae isobuilder.", slot=self._reset))
        self.body.addLayout(row)
        adv = Collapsible("Opciones avanzadas", "Categorías del catálogo.")
        arow = QHBoxLayout()
        arow.addWidget(button("Añadir categoría…", "Crea una categoría nueva en la lista.",
                              slot=self._add_category))
        arow.addStretch(1)
        adv.body.addLayout(arow)
        self.body.addWidget(adv)
        self.catalog = Catalog()

    def _path(self) -> Path:
        if not self.project.catalog_file:
            self.project.catalog_file = "catalog.toml"
        return self.project.catalog_path()

    def load(self, p: Project) -> None:
        super().load(p)
        self.own.load(p)
        path = p.catalog_path()
        self.catalog = load_catalog(path if path and path.is_file() else BUILTIN_FILE)
        self._fill()

    def _fill(self) -> None:
        self.tree.blockSignals(True)
        self.tree.clear()
        for cat in self.catalog.categories:
            top = QTreeWidgetItem([cat.name])
            top.setData(0, Qt.UserRole, ("cat", cat.id))
            for it in cat.items:
                source = " ".join(it.packages) + ("  (AUR)" if it.aur else "")
                if it.flatpak:
                    source = " ".join(f"Flathub: {r}" for r in it.flatpak)
                child = QTreeWidgetItem([it.name, it.description, source])
                child.setData(0, Qt.UserRole, ("item", it.id))
                child.setFlags(child.flags() | Qt.ItemIsUserCheckable)
                child.setCheckState(0, Qt.Checked if it.default else Qt.Unchecked)
                tip = it.description or it.name
                if it.aur:
                    tip += "\nViene de AUR: se compila al crear la ISO."
                if it.flatpak:
                    tip += "\nViene de Flathub: se descarga al instalar (añade Flatpak y Flathub)."
                if it.group:
                    tip += "\nEs una variante: al instalar solo se puede elegir una del grupo «" \
                           + it.group + "»."
                child.setToolTip(0, tip)
                top.addChild(child)
            self.tree.addTopLevelItem(top)
            top.setExpanded(True)
        self.tree.blockSignals(False)
        self._update_count()

    def _checked(self) -> int:
        return sum(1 for i in range(self.tree.topLevelItemCount())
                   for j in range(self.tree.topLevelItem(i).childCount())
                   if self.tree.topLevelItem(i).child(j).checkState(0) == Qt.Checked)

    def _update_count(self) -> None:
        n = self._checked()
        self.count.setText(f"{n} programa{'s' if n != 1 else ''} marcado{'s' if n != 1 else ''} de serie")

    def _sync_defaults(self) -> None:
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            for j in range(top.childCount()):
                child = top.child(j)
                item = self.catalog.item(child.data(0, Qt.UserRole)[1])
                if item:
                    item.default = child.checkState(0) == Qt.Checked

    def store(self, p: Project) -> None:
        if self.project is None:
            return
        self.own.store(p)
        self._sync_defaults()
        save_catalog(self.catalog, self._path())

    def is_done(self, p: Project) -> bool:
        path = p.catalog_path()
        return bool(path and path.is_file())

    def _selected_category(self) -> Category | None:
        cur = self.tree.currentItem()
        if cur is None:
            return self.catalog.categories[0] if self.catalog.categories else None
        if cur.parent():
            cur = cur.parent()
        cid = cur.data(0, Qt.UserRole)[1]
        return next((c for c in self.catalog.categories if c.id == cid), None)

    def _add_item(self) -> None:
        cat = self._selected_category()
        if cat is None:
            return
        self._sync_defaults()
        dlg = ProgramDialog(self, None)
        if dlg.exec() and dlg.result_data:
            base = (dlg.result_data["packages"] or dlg.result_data["flatpak"])[0].lower()
            new_id, n = base, 2
            while self.catalog.item(new_id):
                new_id, n = f"{base}-{n}", n + 1
            cat.items.append(CatalogItem(id=new_id, default=True, **dlg.result_data))
            self._fill()

    def _edit(self, tree_item: QTreeWidgetItem, _col: int) -> None:
        kind, ident = tree_item.data(0, Qt.UserRole)
        if kind != "item":
            return
        self._sync_defaults()
        item = self.catalog.item(ident)
        dlg = ProgramDialog(self, item)
        if dlg.exec() and dlg.result_data:
            for k, v in dlg.result_data.items():
                setattr(item, k, v)
            self._fill()

    def _add_category(self) -> None:
        from .widgets import FormDialog
        dlg = FormDialog(self, "Categoría nueva", [("name", "Nombre", "", "Por ejemplo: Ciencia")])
        if dlg.exec() and dlg.values()["name"]:
            self._sync_defaults()
            name = dlg.values()["name"]
            cid = "".join(c for c in name.lower() if c.isalnum()) or "cat"
            self.catalog.categories.append(Category(id=cid, name=name))
            self._fill()

    def _remove(self) -> None:
        cur = self.tree.currentItem()
        if cur is None:
            return
        self._sync_defaults()
        kind, ident = cur.data(0, Qt.UserRole)
        if kind == "cat":
            if QMessageBox.question(self, "Quitar categoría",
                                    f"¿Quitar la categoría «{cur.text(0)}» y todos sus programas?") \
                    != QMessageBox.Yes:
                return
            self.catalog.categories = [c for c in self.catalog.categories if c.id != ident]
        else:
            for c in self.catalog.categories:
                c.items = [i for i in c.items if i.id != ident]
        self._fill()

    def _reset(self) -> None:
        if QMessageBox.question(self, "Volver a la lista recomendada",
                                "Se perderán los programas que hayas añadido o cambiado. ¿Seguir?") \
                == QMessageBox.Yes:
            self.catalog = load_catalog(BUILTIN_FILE)
            self._fill()


# --- 3. Tu escritorio ----------------------------------------------------------------------------


class PlasmaPage(Page):
    TITLE = "Tu escritorio"
    NAV = "Tu escritorio"
    OWN_PRIMARY = True
    HELP = ("Si te gusta cómo tienes tu Plasma (paneles, colores, tema, fondo de pantalla, atajos), "
            "cópialo: será el escritorio que verá quien instale tu distro. Nunca se copian "
            "contraseñas, cuentas ni tus archivos personales.")

    def __init__(self) -> None:
        super().__init__()
        self.state = HelpCard("", "", "WarnCard")
        self.body.addWidget(self.state)
        row = QHBoxLayout()
        self.capture_btn = big_button("Copiar mi escritorio ahora",
                                      "Copia tu configuración de Plasma actual a la distro.\n"
                                      "Si después cambias algo de tu escritorio, vuelve a pulsar.",
                                      self._capture)
        row.addWidget(self.capture_btn)
        row.addStretch(1)
        self.body.addLayout(row)
        self.enabled = QCheckBox("Ofrecer mi escritorio en el instalador")
        self.enabled.setToolTip("Si lo quitas, quien instale tu distro tendrá Plasma tal como viene,\n"
                                "sin tus cambios.")
        self.body.addWidget(self.enabled)
        files = Collapsible("Ver qué se ha copiado", "Lista de archivos de configuración copiados.")
        self.files = QListWidget()
        self.files.setToolTip("Archivos copiados (relativos a tu carpeta personal).")
        self.files.setMinimumHeight(240)
        files.body.addWidget(self.files)
        self.body.addWidget(files)
        adv = Collapsible("Opciones avanzadas", "Nombre del escritorio en el instalador.")
        self.profile_name = QLineEdit()
        self.profile_name.setToolTip("Cómo aparece tu escritorio en la lista del instalador.")
        adv.body.addWidget(_field("Nombre en el instalador"))
        adv.body.addWidget(self.profile_name)
        self.body.addWidget(adv)
        self.body.addStretch(1)

    def load(self, p: Project) -> None:
        super().load(p)
        self.enabled.setChecked(p.plasma_capture)
        self.profile_name.setText(p.plasma_profile_name or f"{p.name} Plasma")
        self._show_existing()

    def _show_existing(self, extra: str = "") -> None:
        skel = self.project.plasma_dir / "skel"
        self.files.clear()
        if skel.is_dir():
            files = sorted(str(f.relative_to(skel)) for f in skel.rglob("*") if f.is_file())
            self.files.addItems(files)
            when = time.strftime("%d/%m/%Y a las %H:%M", time.localtime(skel.stat().st_mtime))
            self.state.set("✓ Tu escritorio ya está copiado",
                           f"{len(files)} archivos, copiados el {when}." + (f"\n{extra}" if extra else ""),
                           "SuccessCard")
            self.capture_btn.setText("Volver a copiar (actualizar)")
        else:
            self.state.set("Todavía no has copiado tu escritorio",
                           "Pulsa el botón para copiarlo. Si no lo haces, se usará Plasma tal como viene.",
                           "WarnCard")
            self.capture_btn.setText("Copiar mi escritorio ahora")

    def _capture(self) -> None:
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            report = capture_plasma(Path.home(), self.project.plasma_dir, self.project.id)
        finally:
            QApplication.restoreOverrideCursor()
        self._show_existing(report.summary())
        if self.go_to:
            self.go_to(None)       # refresca las marcas de la barra lateral

    def store(self, p: Project) -> None:
        p.plasma_capture = self.enabled.isChecked()
        p.plasma_profile_name = self.profile_name.text().strip()

    def is_done(self, p: Project) -> bool:
        return (p.plasma_dir / "skel").is_dir() or not p.plasma_capture


# --- 4. Crear la ISO -----------------------------------------------------------------------------


class _BuildBridge(QObject):
    event = Signal(object)
    finished = Signal(str, str)      # ruta de la ISO (o ""), error (o "")


def _checks_view(parent_layout) -> tuple[QVBoxLayout, list[CheckRow]]:
    box = QVBoxLayout()
    box.setSpacing(6)
    parent_layout.addLayout(box)
    return box, []


class BuildPage(Page):
    TITLE = "Crear la ISO"
    NAV = "Crear la ISO"
    OWN_PRIMARY = True
    HELP = ("Aquí se fabrica la ISO: el archivo que luego se graba en un USB para instalar tu distro. "
            "Primero compruebo que está todo listo. La primera vez tarda entre 20 minutos y una hora "
            "(descarga y compila paquetes); las siguientes, bastante menos. Puedes seguir usando el "
            "ordenador mientras tanto.")

    def __init__(self, before_build) -> None:
        super().__init__()
        self.before_build = before_build
        self.body.addWidget(label("Antes de empezar", "Section"))
        self.checks_box, self.check_rows = _checks_view(self.body)
        recheck = QHBoxLayout()
        self.recheck_btn = button("Volver a comprobar", "Repite las comprobaciones.", slot=self.refresh_checks)
        recheck.addWidget(self.recheck_btn)
        recheck.addStretch(1)
        self.body.addLayout(recheck)

        row = QHBoxLayout()
        self.build_btn = big_button("Crear la ISO", "Empieza a fabricar la ISO.", lambda: self._start(False))
        self.cancel_btn = button("Cancelar", "Detiene la creación. Lo ya descargado se aprovecha\n"
                                 "la próxima vez.", "Danger", self._cancel)
        self.cancel_btn.setVisible(False)
        row.addWidget(self.build_btn)
        row.addWidget(self.cancel_btn)
        row.addStretch(1)
        self.body.addLayout(row)
        self.why = label("", "Help")
        self.body.addWidget(self.why)

        self.progress_box = QWidget()
        self.progress_box.setObjectName("Transparent")
        pl = QVBoxLayout(self.progress_box)
        pl.setContentsMargins(0, 0, 0, 0)
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.steps = QListWidget()
        self.steps.setObjectName("Steps")
        self.steps.setFocusPolicy(Qt.NoFocus)
        self.steps.setSelectionMode(QListWidget.NoSelection)
        self.steps.setToolTip("Los pasos para crear la ISO y por cuál va.")
        self.steps.setFixedHeight(len(STEPS) * 28 + 8)
        self.activity = elide_label()
        self.elapsed = label("", "Help")
        pl.addWidget(self.progress)
        pl.addWidget(self.steps)
        pl.addWidget(self.activity)
        pl.addWidget(self.elapsed)
        self.progress_box.setVisible(False)
        self.body.addWidget(self.progress_box)

        self.result = HelpCard("", "", "SuccessCard")
        self.result.setVisible(False)
        self.try_btn = button("Probarla ahora", "Arranca la ISO en una máquina virtual (paso 5).",
                              "Primary", lambda: self.go_to and self.go_to(TestPage))
        self.folder_btn = button("Abrir la carpeta", "Abre la carpeta donde está la ISO.",
                                 slot=lambda: open_path(self.project.out_dir))
        self.usb_btn = button("Cómo grabarla en un USB", "Explica cómo pasar la ISO a un pendrive.",
                              slot=lambda: QMessageBox.information(self, "Grabar la ISO en un USB", USB_HELP))
        self.copy_btn = button("Copiar el informe", "Copia el registro completo para pedir ayuda.",
                               slot=self._copy_log)
        for b in (self.try_btn, self.folder_btn, self.usb_btn, self.copy_btn):
            self.result.buttons.addWidget(b)
        self.result.buttons.addStretch(1)
        self.body.addWidget(self.result)

        self.details = Collapsible("Detalles técnicos", "El registro completo de lo que se está haciendo.")
        self.log = QPlainTextEdit()
        self.log.setObjectName("Log")
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(20000)
        self.log.setMinimumHeight(320)
        self.log.setToolTip("Todo lo que se ejecuta. También se guarda en work/build.log del proyecto.")
        self.details.body.addWidget(self.log)
        self.body.addWidget(self.details)

        adv = Collapsible("Opciones avanzadas", "Opciones para probar más rápido.")
        self.skip_aur = QCheckBox("Sin programas de AUR (más rápido; la ISO no llevará Brave)")
        self.skip_aur.setToolTip("Útil para una primera prueba rápida: no compila nada de AUR.")
        self.dry_btn = button("Simular sin crear nada", "Enseña los pasos y comandos en «Detalles técnicos»\n"
                              "sin ejecutar nada.", slot=lambda: self._start(True))
        self.fast = QCheckBox("Compresión rápida (para probar)")
        self.fast.setToolTip("Comprime el sistema de la ISO con zstd en vez de xz: ese paso pasa de\n"
                             "minutos a segundos, pero la ISO sale algo más grande.\n"
                             "Para la ISO que vayas a publicar, déjalo desmarcado.")
        adv.body.addWidget(self.skip_aur)
        adv.body.addWidget(self.fast)
        adv.body.addWidget(self.dry_btn, 0, Qt.AlignLeft)
        self.body.addWidget(adv)
        self.body.addStretch(1)

        self.bridge = _BuildBridge()
        self.bridge.event.connect(self._on_event)
        self.bridge.finished.connect(self._on_finished)
        self.check_task = _Task()
        self.check_task.finished.connect(self._show_checks)
        self.install_task = _Task()
        self.install_task.finished.connect(self._installed)
        self.runner: Runner | None = None
        self.running = False
        self.checks_ok = False
        self.started_at = 0.0

    # comprobaciones ---------------------------------------------------------------------------

    def load(self, p: Project) -> None:
        super().load(p)
        self.refresh_checks()
        self._show_last_iso()

    def refresh_checks(self) -> None:
        if self.project is None or self.running:
            return
        self.recheck_btn.setEnabled(False)
        self._set_rows([(None, "Comprobando…", "")] * 3, [])
        self.checks_ok = False
        self._update_start()
        project = self.project
        self.check_task.run(lambda: readiness.build_checks(project))

    def _set_rows(self, rows, checks) -> None:
        while len(self.check_rows) < len(rows):
            r = CheckRow()
            r.fix.clicked.connect(lambda _=False, row=r: self._fix(row))
            self.check_rows.append(r)
            self.checks_box.addWidget(r)
        for i, r in enumerate(self.check_rows):
            r.setVisible(i < len(rows))
            if i < len(rows):
                ok, title, detail = rows[i]
                r.show_check(ok, title, detail)
                fix = checks[i].fix if i < len(checks) else ""
                r.fix.setProperty("fix", fix)
                r.fix.setVisible(bool(fix) and not ok)
                if fix.startswith("install:"):
                    r.fix.setText("Instalar ahora")
                    r.fix.setObjectName("Primary")
                    r.fix.setToolTip(f"Instala {fix.split(':', 1)[1]}. Te pedirá tu contraseña.")
                    r.fix.style().unpolish(r.fix)
                    r.fix.style().polish(r.fix)

    def _show_checks(self, checks, error: str) -> None:
        self.recheck_btn.setEnabled(True)
        if error or checks is None:
            self._set_rows([(False, "No se pudo comprobar", error)], [])
            return
        self._set_rows([(c.ok, c.title, c.detail) for c in checks], checks)
        self.checks_ok = readiness.all_ok(checks)
        self._update_start()

    def _fix(self, row: CheckRow) -> None:
        fix = row.fix.property("fix") or ""
        if fix.startswith("install:"):
            row.fix.setEnabled(False)
            row.fix.setText("Instalando…")
            self.install_task.run(lambda: install_packages([fix.split(":", 1)[1]]))

    def _installed(self, _res, error: str) -> None:
        for r in self.check_rows:
            r.fix.setEnabled(True)
        if error:
            QMessageBox.warning(self, "No se pudo instalar", error)
        self.refresh_checks()

    def _update_start(self) -> None:
        self.build_btn.setEnabled(self.checks_ok and not self.running)
        if self.running:
            self.why.setText("")
        elif not self.checks_ok:
            self.why.setText("Primero hay que resolver lo marcado con ✗ (arriba).")
        else:
            self.why.setText("Todo listo. Pulsa «Crear la ISO».")

    # construcción -----------------------------------------------------------------------------

    def _show_last_iso(self) -> None:
        if self.running:
            return
        isos = sorted(self.project.out_dir.glob("*.iso"), key=lambda f: f.stat().st_mtime, reverse=True)
        if isos:
            self._result_ok(isos[0], previous=True)
        else:
            self.result.setVisible(False)

    def _result_ok(self, iso: Path, previous: bool = False) -> None:
        size = iso.stat().st_size / 1024 ** 3 if iso.exists() else 0
        title = "Tu última ISO" if previous else "¡Tu ISO está lista!"
        self.result.set(f"✓ {title}", f"{iso.name}  ·  {size:.1f} GB\nEn {iso.parent}", "SuccessCard")
        for b in (self.try_btn, self.folder_btn, self.usb_btn):
            b.setVisible(True)
        self.copy_btn.setVisible(False)
        self.result.setVisible(True)

    def _start(self, dry: bool) -> None:
        if not self.before_build():
            return
        self.running = True
        self.started_at = time.monotonic()
        self.log.clear()
        self.result.setVisible(False)
        self.progress_box.setVisible(True)
        self.progress.setRange(0, len(STEPS))
        self.progress.setValue(0)
        self.steps.clear()
        for s in STEPS:
            self.steps.addItem(QListWidgetItem("○  " + FRIENDLY_STEPS.get(s, s)))
        self.cancel_btn.setVisible(True)
        self.dry_btn.setEnabled(False)
        self._update_start()
        project = self.project
        opts = BuildOptions(dry_run=dry, skip_aur=self.skip_aur.isChecked(),
                            fast_compression=self.fast.isChecked())
        self.runner = Runner(self.bridge.event.emit, dry_run=dry, interactive=False,
                             log_path=project.work_dir / "build.log")

        def work() -> None:
            try:
                iso = build(project, opts=opts, runner=self.runner)
                self.bridge.finished.emit(str(iso or ""), "")
            except (BuildError, OSError) as exc:
                self.bridge.finished.emit("", str(exc))
        threading.Thread(target=work, daemon=True).start()

    def _mark(self, index: int, symbol: str) -> None:
        item = self.steps.item(index)
        if item:
            item.setText(symbol + item.text()[1:])

    def _on_event(self, ev: Event) -> None:
        if ev.kind == "step":
            for i in range(ev.index):
                self._mark(i, "✓")
            self._mark(ev.index, "●")
            self.progress.setValue(ev.index)
            self.activity.setText(FRIENDLY_STEPS.get(ev.text, ev.text) + "…")
            self.log.appendPlainText(f"\n== {ev.text}")
        elif ev.kind == "command":
            self.log.appendPlainText(f"$ {ev.text}")
        elif ev.kind == "auth":
            self.log.appendPlainText(f"\n🔑 Se va a pedir la contraseña de administrador. {ev.text}")
            self.activity.setText(f"🔑 Pide la contraseña de administrador. {ev.text}")
        elif ev.kind in ("line", "done"):
            self.log.appendPlainText(ev.text)
            if ev.text.strip():
                self.activity.setText(ev.text.strip()[:200])
        mins = int(time.monotonic() - self.started_at) // 60
        self.elapsed.setText(f"Llevas {mins} min." if mins else "")

    def _on_finished(self, iso: str, error: str) -> None:
        self.running = False
        self.cancel_btn.setVisible(False)
        self.dry_btn.setEnabled(True)
        self._update_start()
        if error:
            for i in range(self.steps.count()):
                if self.steps.item(i).text().startswith("●"):
                    self._mark(i, "✗")
            cancelled = self.runner is not None and self.runner.cancelled
            self.result.set("Creación cancelada" if cancelled else "✗ No se pudo crear la ISO",
                            "" if cancelled else
                            f"{error}\n\nEn «Detalles técnicos» (abajo) está todo lo que pasó. Si no "
                            "sabes qué significa, pulsa «Copiar el informe» y pide ayuda con él.",
                            "WarnCard" if cancelled else "ErrorCard")
            for b in (self.try_btn, self.folder_btn, self.usb_btn):
                b.setVisible(False)
            self.copy_btn.setVisible(not cancelled)
            self.result.setVisible(True)
            if not cancelled:
                self.details.set_expanded(True)
            return
        for i in range(self.steps.count()):
            self._mark(i, "✓")
        self.progress.setValue(self.progress.maximum())
        self.activity.setText("")
        if iso:
            self._result_ok(Path(iso))
        else:
            self.result.set("Simulación terminada", "No se ha creado nada. Los pasos están en «Detalles "
                            "técnicos».", "HelpCard")
            for b in (self.try_btn, self.folder_btn, self.usb_btn, self.copy_btn):
                b.setVisible(False)
            self.result.setVisible(True)
            self.details.set_expanded(True)
        if self.go_to:
            self.go_to(None)

    def _cancel(self) -> None:
        if self.runner and QMessageBox.question(
                self, "Cancelar", "¿Detener la creación de la ISO?") == QMessageBox.Yes:
            self.runner.cancel()

    def _copy_log(self) -> None:
        QGuiApplication.clipboard().setText(self.log.toPlainText()[-60000:])
        self.copy_btn.setText("Copiado ✓")

    def is_done(self, p: Project) -> bool:
        return any(p.out_dir.glob("*.iso"))


# --- 5. Probarla ---------------------------------------------------------------------------------


class TestPage(Page):
    TITLE = "Probarla"
    NAV = "Probarla"
    OWN_PRIMARY = True
    HELP = ("Arranca tu ISO dentro de una ventana, como si fuera otro ordenador. Puedes incluso "
            "instalarla ahí: se instala en un disco de prueba, nunca en el tuyo. Cuando te guste, "
            "grábala en un USB.")

    def __init__(self) -> None:
        super().__init__()
        self.empty = HelpCard("Todavía no hay ninguna ISO",
                              "Primero créala en el paso 4.", "WarnCard")
        self.empty.buttons.addWidget(button("Ir a «Crear la ISO»", "Vuelve al paso 4.", "Primary",
                                            lambda: self.go_to and self.go_to(BuildPage)))
        self.empty.buttons.addStretch(1)
        self.body.addWidget(self.empty)

        self.iso_label = label("", "Section")
        self.iso = combo([], "Qué ISO probar (la más reciente sale primero).")
        self.body.addWidget(self.iso_label)
        self.body.addWidget(self.iso)
        self.checks_box, self.check_rows = _checks_view(self.body)
        row = QHBoxLayout()
        self.run_btn = big_button("Arrancar en una máquina virtual",
                                  "Abre una ventana con un ordenador virtual que arranca tu ISO.\n"
                                  "Tiene un disco de prueba de 40 GB para instalarla.", self._run_vm)
        row.addWidget(self.run_btn)
        row.addStretch(1)
        self.body.addLayout(row)
        self.status = label("", "Help")
        self.body.addWidget(self.status)
        tips = HelpCard("Consejos", "• Se abre en virt-manager («isobuilder-» y el nombre de tu distro): desde ahí "
                        "puedes volver a arrancarla, cambiarla o borrarla.\n"
                        "• Si el ratón se queda atrapado dentro de la ventana, pulsa Ctrl+Alt "
                        "(Ctrl+Alt+G si se abrió con QEMU) para soltarlo.\n• Al arrancar sale un menú: elige la primera opción.\n"
                        "• El instalador se abre solo. Lo que instales ahí no toca tu ordenador.")
        self.body.addWidget(tips)
        usb = HelpCard("¿Funciona bien? Pásala a un USB", "Con un USB puedes instalarla en cualquier "
                       "ordenador de verdad.", "SuccessCard")
        usb.buttons.addWidget(button("Cómo grabarla en un USB", "Explica cómo pasar la ISO a un pendrive.",
                                     slot=lambda: QMessageBox.information(self, "Grabar la ISO en un USB",
                                                                          USB_HELP)))
        usb.buttons.addStretch(1)
        self.body.addWidget(usb)

        adv = Collapsible("Opciones avanzadas", "Otras formas de probar.")
        self.bios = QCheckBox("Simular un ordenador antiguo (BIOS en vez de UEFI)")
        self.bios.setToolTip("Para comprobar que también arranca en equipos viejos.")
        self.nogl = QCheckBox("Sin aceleración gráfica")
        self.nogl.setToolTip("Simula una gráfica sencilla: comprueba que el instalador\n"
                             "funciona aunque no haya OpenGL.")
        adv.body.addWidget(self.bios)
        adv.body.addWidget(self.nogl)
        arow = QHBoxLayout()
        arow.addWidget(button("Vaciar el disco de prueba", "Borra el disco virtual (solo el de prueba)\n"
                              "para volver a instalar desde cero.", slot=self._reset_disk))
        arow.addWidget(button("Ver el instalador sin ISO", "Abre el instalador en una terminal en modo\n"
                              "demostración. No instala nada.", slot=self._demo))
        arow.addStretch(1)
        adv.body.addLayout(arow)
        self.body.addWidget(adv)
        self.body.addStretch(1)
        self.install_task = _Task()
        self.install_task.finished.connect(self._installed)

    def load(self, p: Project) -> None:
        super().load(p)
        self.iso.clear()
        for iso in sorted(p.out_dir.glob("*.iso"), key=lambda f: f.stat().st_mtime, reverse=True):
            self.iso.addItem(iso.name, str(iso))
        self._refresh()

    def _refresh(self) -> None:
        has = self.iso.count() > 0
        self.empty.setVisible(not has)
        self.iso_label.setText("ISO que se va a probar")
        for w in (self.iso_label, self.iso):
            w.setVisible(has)
        self.iso.setEnabled(self.iso.count() > 1)
        checks = readiness.vm_checks()
        while len(self.check_rows) < len(checks):
            r = CheckRow()
            r.fix.clicked.connect(lambda _=False, row=r: self._fix(row))
            self.check_rows.append(r)
            self.checks_box.addWidget(r)
        for r, c in zip(self.check_rows, checks):
            r.show_check(c.ok, c.title, c.detail)
            r.setVisible(not c.ok)          # lo que ya está bien no hace falta enseñarlo
            r.fix.setProperty("fix", c.fix)
            r.fix.setVisible(bool(c.fix))
            r.fix.setEnabled(True)
            r.fix.setText("Instalar ahora")
            r.fix.setToolTip("Te pedirá tu contraseña.")
        ok = readiness.all_ok(checks)
        self.run_btn.setEnabled(has and ok)
        self.status.setText("" if has and ok else
                            "Primero crea la ISO (paso 4)." if not has else "Falta instalar lo de arriba.")

    def _fix(self, row: CheckRow) -> None:
        fix = row.fix.property("fix") or ""
        if fix.startswith("install:"):
            row.fix.setText("Instalando…")
            row.fix.setEnabled(False)
            self.install_task.run(lambda: install_packages([fix.split(":", 1)[1]]))

    def _installed(self, _res, error: str) -> None:
        if error:
            QMessageBox.warning(self, "No se pudo instalar", error)
        self._refresh()

    def _disk(self) -> Path:
        return self.project.work_dir / "test.qcow2"

    def _reset_disk(self) -> None:
        if QMessageBox.question(self, "Vaciar el disco de prueba",
                                "Se borra el disco virtual de prueba (no el tuyo). ¿Seguir?") == QMessageBox.Yes:
            from ..core import vm
            vm.remove_domain(vm.domain_name(self.project.id))   # suelta el disco si estaba en uso
            self._disk().unlink(missing_ok=True)
            self.status.setText("Disco de prueba vaciado: la próxima vez empezará de cero.")

    def _run_vm(self) -> None:
        from ..cli import vm_command
        iso = self.iso.currentData()
        disk = self._disk()
        disk.parent.mkdir(parents=True, exist_ok=True)
        if not disk.exists():
            subprocess.run(["qemu-img", "create", "-f", "qcow2", str(disk), "40G"], check=False,
                           capture_output=True)
        from ..core import vm
        if vm.libvirt_available():
            # En libvirt: sale en virt-manager para arrancarla, cambiarla o borrarla desde ahí.
            self.status.setText("Abriendo la máquina virtual en virt-manager…")
            QApplication.processEvents()
            ok, msg = vm.start(self.project.id, Path(iso), disk, self.bios.isChecked(),
                               not self.nogl.isChecked())
            if ok:
                self.status.setText(msg)
                return
            self.status.setText(f"libvirt no pudo ({msg}); se abre con QEMU.")
        cmd = vm_command(Path(iso), disk, self.bios.isChecked(), not self.nogl.isChecked())
        subprocess.Popen(cmd, start_new_session=True)
        self.status.setText("Abriendo la máquina virtual… (puede tardar unos segundos en aparecer)")

    def _demo(self) -> None:
        cmd = [sys.executable, "-m", "isoinstall", "--demo"]
        for term, args in (("kitty", []), ("konsole", ["-e"]), ("foot", []), ("xterm", ["-e"])):
            if shutil.which(term):
                subprocess.Popen([term, *args, *cmd], start_new_session=True)
                self.status.setText(f"Instalador abierto en {term} (modo demostración).")
                return
        self.status.setText("No encuentro ninguna terminal (kitty, konsole, foot o xterm).")

    def is_done(self, p: Project) -> bool:
        return (p.work_dir / "test.qcow2").exists()


# --- Avanzado ------------------------------------------------------------------------------------


class PackagesPage(Page):
    TITLE = "Avanzado"
    NAV = "Avanzado"
    HELP_TITLE = "Normalmente no hace falta tocar nada aquí"
    HELP = ("Paquetes extra que se compilan de AUR y herramientas para la ISO en sí. Lo que elige "
            "el usuario al instalar, y tus propios programas, está en «Programas». Si añades algo "
            "de AUR, se instala también yay para poder actualizarlo.")

    def __init__(self) -> None:
        super().__init__()
        valid = lambda name: bool(PKG_RE.match(name))  # noqa: E731
        self.nvidia = QCheckBox("Incluir drivers NVIDIA para gráficas antiguas (recomendado)")
        self.nvidia.setToolTip("Las GTX 900/1000 y GTX 600/700 solo tienen driver bueno en AUR.\n"
                               "Solo se instala en los ordenadores que tengan esas gráficas.\n"
                               "Sin esto, esas gráficas usarán el driver libre (más lento).")
        self.body.addWidget(self.nvidia)

        self.body.addWidget(label("Paquetes extra de AUR", "Section"))
        self.aur = ListEditor("nombre-del-paquete …", "Paquetes de AUR que se compilan y van dentro de la ISO.",
                              valid)
        self.aur.setMinimumHeight(160)
        self.body.addWidget(self.aur)
        self.body.addWidget(label("Herramientas extra solo para la ISO (no se instalan)", "Section"))
        self.live = ListEditor("htop …", "Programas disponibles al arrancar la ISO, por ejemplo\n"
                               "herramientas de rescate. No se instalan en el sistema.", valid)
        self.live.setMinimumHeight(140)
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
