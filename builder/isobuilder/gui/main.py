"""Ventana principal de isobuilder (PySide6): una bienvenida y un asistente de 5 pasos."""

from __future__ import annotations

import sys
import tempfile
import traceback
from pathlib import Path

from PySide6.QtCore import QSettings
from PySide6.QtGui import QGuiApplication, QKeySequence, QShortcut
from PySide6.QtWidgets import (QApplication, QFileDialog, QHBoxLayout, QLineEdit, QListWidget,
                               QListWidgetItem, QMainWindow, QMessageBox, QStackedWidget, QVBoxLayout,
                               QWidget)

from ..core import hostinfo, localrepo
from ..core.newproject import create_project, default_folder
from ..core.project import ProjectError, load_project, make_id
from ..core.tomlwrite import save_project
from . import qss
from .pages import BuildPage, PackagesPage, PlasmaPage, ProjectPage, SoftwarePage, TestPage
from .widgets import HelpCard, big_button, button, combo, combo_value, label

NAV_TIPS = {
    "Tu distro": "Nombre, idioma, teclado y zona horaria.",
    "Programas": "Qué programas vienen marcados al instalar.",
    "Tu escritorio": "Copiar tu Plasma para que sea el de la distro.",
    "Crear la ISO": "Fabricar la ISO.",
    "Probarla": "Arrancarla en una máquina virtual y grabarla en un USB.",
    "Avanzado": "Opciones que normalmente no hace falta tocar.",
}
GUIDED_STEPS = 5          # los cinco primeros son el camino; «Avanzado» va aparte


class WelcomePage(QWidget):
    """Lo primero que se ve sin proyecto: qué es esto y un solo campo para empezar."""

    def __init__(self, window: "MainWindow") -> None:
        super().__init__()
        self.setObjectName("Page")
        self.window_ = window
        self.folder: Path | None = None
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        col = QWidget()
        col.setObjectName("Transparent")
        col.setMaximumWidth(760)
        lay = QVBoxLayout(col)
        lay.setSpacing(14)
        lay.addWidget(label("Crea tu propia distro de Linux", "BigTitle"))
        lay.addWidget(label("isobuilder te guía paso a paso para crear una ISO: el archivo que se graba "
                            "en un USB para instalar tu sistema en cualquier ordenador. Se basa en Arch "
                            "Linux o en Void Linux y lleva su propio instalador. Tu ordenador no se toca: todo se prueba "
                            "en una máquina virtual.", "Lead"))
        steps = QHBoxLayout()
        for n, title, text in (("1", "Personalízala", "Nombre, idioma, programas y tu escritorio."),
                               ("2", "Créala", "Un botón. Se descarga y se monta sola."),
                               ("3", "Pruébala", "En una ventana, y luego en un USB.")):
            steps.addWidget(HelpCard(f"{n}.  {title}", text, "Card"))
        lay.addLayout(steps)
        lay.addSpacing(8)
        lay.addWidget(label("¿Cómo se va a llamar tu distro?", "FieldLabel"))
        self.name = QLineEdit()
        self.name.setPlaceholderText("Por ejemplo: Zebus OS")
        self.name.setToolTip("El nombre que verá todo el mundo. Lo podrás cambiar después.")
        self.name.textChanged.connect(self._update)
        self.name.returnPressed.connect(self._create)
        lay.addWidget(self.name)
        base_row = QHBoxLayout()
        base_row.addWidget(label("Basada en", "FieldLabel", wrap=False))
        self.base = combo([("Arch Linux", "arch"), ("Void Linux (glibc)", "void")],
                          "La distribución en la que se basa la tuya. Si dudas, Arch: es la que\n"
                          "admite todo (AUR y tus propios programas). Lo podrás cambiar en el paso 1.")
        base_row.addWidget(self.base)
        base_row.addStretch(1)
        lay.addLayout(base_row)
        where = QHBoxLayout()
        self.where = label("", "Help")
        where.addWidget(self.where, 1)
        where.addWidget(button("Cambiar carpeta…", "Elige otra carpeta donde guardar el proyecto.",
                               slot=self._pick_folder))
        lay.addLayout(where)
        row = QHBoxLayout()
        self.create_btn = big_button("Crear mi distro", "Crea el proyecto y pasa al primer paso.", self._create)
        row.addWidget(self.create_btn)
        row.addWidget(button("Abrir una que ya tengo…", "Abre un proyecto creado antes (archivo distro.toml).",
                             slot=window.open_dialog))
        row.addStretch(1)
        lay.addLayout(row)
        lay.addWidget(label("Viene en español de España (idioma, teclado y hora de Madrid); "
                            "podrás cambiarlo en el paso 1.", "Help"))
        outer.addStretch(1)
        h = QHBoxLayout()
        h.addStretch(1)
        h.addWidget(col, 4)
        h.addStretch(1)
        outer.addLayout(h)
        outer.addStretch(2)
        self._update()

    def _target(self) -> Path:
        if self.folder:
            return self.folder / make_id(self.name.text() or "midistro")
        return default_folder(self.name.text() or "midistro")

    def _update(self) -> None:
        ok = bool(self.name.text().strip())
        self.create_btn.setEnabled(ok)
        self.create_btn.setToolTip("Crea el proyecto y pasa al primer paso." if ok else
                                   "Escribe primero un nombre.")
        self.where.setText(f"Se guardará en {self._target()}")

    def _pick_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Carpeta donde guardar el proyecto", str(Path.home()))
        if folder:
            self.folder = Path(folder)
            self._update()

    def _create(self) -> None:
        name = self.name.text().strip()
        if not name:
            return
        try:
            toml = create_project(self._target(), name, hostinfo.HostLocale(),
                                  base=combo_value(self.base) or "arch")
        except ProjectError as exc:
            QMessageBox.warning(self, "No se pudo crear", str(exc))
            return
        self.window_.prefill_own(toml)
        self.window_.open_project(toml)


# Alto suficiente para que «Programas» (tus programas y la lista del catálogo) se vea sin scroll,
# pero sin pasarse nunca del alto útil de la pantalla (sin paneles) en monitores pequeños.
WINDOW_SIZE = (1180, 970)


def initial_size() -> tuple[int, int]:
    width, height = WINDOW_SIZE
    screen = QGuiApplication.primaryScreen()
    if screen is not None:
        area = screen.availableGeometry()
        width, height = min(width, area.width()), min(height, area.height())
    return width, height


class MainWindow(QMainWindow):
    def __init__(self, autoload: bool = True, settings: QSettings | None = None) -> None:
        super().__init__()
        self.setWindowTitle("isobuilder")
        self.resize(*initial_size())
        # Los tests pasan su propio QSettings: nunca tocan la configuración real del usuario.
        self.settings = settings or QSettings("isobuilder", "isobuilder")
        self.project = None
        self._disk: tuple = ()          # cómo estaban los ficheros del proyecto al leerlos o guardarlos

        self.pages = [ProjectPage(), SoftwarePage(), PlasmaPage(), BuildPage(self.save), TestPage(),
                      PackagesPage()]
        for page in self.pages:
            page.go_to = self.go_to

        self.nav = QListWidget()
        self.nav.setObjectName("Nav")
        self.nav.setFixedWidth(210)
        for page in self.pages:
            item = QListWidgetItem(page.NAV)
            item.setToolTip(NAV_TIPS.get(page.NAV, ""))
            self.nav.addItem(item)
        self.stack = QStackedWidget()
        for page in self.pages:
            self.stack.addWidget(page)
        self.nav.currentRowChanged.connect(self._switch)

        top = QWidget()
        top.setObjectName("TopBar")
        tl = QHBoxLayout(top)
        tl.setContentsMargins(16, 10, 16, 10)
        self.path_label = label("", "ProjectPath", wrap=False)
        tl.addWidget(self.path_label, 1)
        self.saved = label("", "Help", wrap=False)
        tl.addWidget(self.saved)
        tl.addWidget(button("Crear o abrir otra distro…",
                            "Vuelve a la pantalla de inicio para crear una distro nueva\n"
                            "o abrir otra que ya tengas. Lo de ahora queda guardado.",
                            slot=self.show_welcome))

        footer = QWidget()
        footer.setObjectName("Footer")
        fl = QHBoxLayout(footer)
        fl.setContentsMargins(20, 10, 20, 10)
        self.back_btn = button("← Atrás", "Vuelve al paso anterior.", slot=lambda: self._step(-1))
        self.step_label = label("", "FooterStep", wrap=False)
        self.next_btn = button("Siguiente →", "Guarda y pasa al siguiente paso.", "Primary",
                               lambda: self._step(1))
        fl.addWidget(self.back_btn)
        fl.addStretch(1)
        fl.addWidget(self.step_label)
        fl.addStretch(1)
        fl.addWidget(self.next_btn)

        body = QWidget()
        bl = QHBoxLayout(body)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(0)
        bl.addWidget(self.nav)
        right = QVBoxLayout()
        right.setSpacing(0)
        right.addWidget(self.stack, 1)
        right.addWidget(footer)
        bl.addLayout(right, 1)
        workspace = QWidget()
        wl = QVBoxLayout(workspace)
        wl.setContentsMargins(0, 0, 0, 0)
        wl.setSpacing(0)
        wl.addWidget(top)
        wl.addWidget(body, 1)

        self.welcome = WelcomePage(self)
        self.root = QStackedWidget()
        self.root.addWidget(self.welcome)
        self.root.addWidget(workspace)
        self.setCentralWidget(self.root)
        QShortcut(QKeySequence.Save, self, activated=self.save)

        last = self.settings.value("last_project", "") if autoload else ""
        # Un proyecto en la carpeta temporal no es de verdad (pruebas): no se reabre.
        if last and Path(last).is_file() and not Path(last).is_relative_to(tempfile.gettempdir()):
            self.open_project(Path(last))

    # navegación -------------------------------------------------------------------------------

    def show_welcome(self) -> None:
        if self.project:
            self.save()
        self.welcome.name.clear()
        self.welcome.folder = None
        self.root.setCurrentWidget(self.welcome)
        self.welcome.name.setFocus()

    def go_to(self, page_class) -> None:
        """Ir a una página (o, con None, solo refrescar las marcas de hecho/pendiente)."""
        if page_class is not None:
            for i, page in enumerate(self.pages):
                if isinstance(page, page_class):
                    self.nav.setCurrentRow(i)
        self._refresh_nav()

    def _step(self, delta: int) -> None:
        self.nav.setCurrentRow(max(0, min(GUIDED_STEPS - 1, self.nav.currentRow() + delta)))

    def _switch(self, row: int) -> None:
        if row < 0:
            return
        current = self.stack.currentWidget()
        if self.project and current is not None and current is not self.pages[row]:
            if not self._keep_mine() and self._reload(row):
                return
            current.store(self.project)
            if not self._save_quiet():
                self.nav.blockSignals(True)
                self.nav.setCurrentRow(self.stack.currentIndex())
                self.nav.blockSignals(False)
                return
            self.pages[row].load(self.project)
        self.stack.setCurrentIndex(row)
        self._refresh_footer(row)
        self._refresh_nav()

    def _refresh_footer(self, row: int) -> None:
        page = self.pages[row]
        guided = row < GUIDED_STEPS
        self.back_btn.setVisible(guided and row > 0)
        self.step_label.setText(f"Paso {row + 1} de {GUIDED_STEPS}" if guided else "")
        last = row >= GUIDED_STEPS - 1
        self.next_btn.setVisible(guided and not last)
        if guided and not last:
            self.next_btn.setText(f"Siguiente: {self.pages[row + 1].NAV} →")
            self.next_btn.setObjectName("" if page.OWN_PRIMARY else "Primary")
            self.next_btn.style().unpolish(self.next_btn)
            self.next_btn.style().polish(self.next_btn)

    def _refresh_nav(self) -> None:
        if not self.project:
            return
        for i, page in enumerate(self.pages):
            item = self.nav.item(i)
            if i < GUIDED_STEPS:
                mark = "✓" if page.is_done(self.project) else str(i + 1)
                item.setText(f"{mark}   {page.NAV}")
            else:
                item.setText(f"⚙   {page.NAV}")

    # proyecto ---------------------------------------------------------------------------------

    def open_dialog(self) -> None:
        base = default_folder("x").parent
        start = str(base if base.is_dir() else Path.home())
        path, _ = QFileDialog.getOpenFileName(self, "Abrir una distro", start, "Proyecto (*.toml)")
        if path:
            self.open_project(Path(path))

    def open_project(self, path: Path) -> bool:
        try:
            self.project = load_project(path)
        except ProjectError as exc:
            QMessageBox.warning(self, "No se puede abrir", str(exc))
            return False
        self.settings.setValue("last_project", str(path))
        self._disk = self._disk_stamp()
        self._show_header()
        self.saved.setText("")
        for page in self.pages:
            page.load(self.project)
        self.root.setCurrentIndex(1)
        self.nav.blockSignals(True)
        self.nav.setCurrentRow(0)
        self.nav.blockSignals(False)
        self.stack.setCurrentIndex(0)
        self._refresh_footer(0)
        self._refresh_nav()
        return True

    def _show_header(self) -> None:
        folder = str(self.project.root)
        home = str(Path.home())
        if folder.startswith(home):
            folder = "~" + folder[len(home):]
        self.path_label.setText(f"Estás editando «{self.project.name}»   ·   guardada en {folder}")
        self.path_label.setToolTip(str(self.project.root))

    # Cambios hechos fuera de la app ----------------------------------------------------------
    # La app guarda el proyecto entero tal como lo tiene en memoria. Si mientras está abierta
    # alguien cambia distro.toml o catalog.toml (a mano, otra ventana, un script), guardar sin
    # mirar los pisaría sin avisar. Por eso se recuerda cómo estaban en el disco al leerlos o
    # guardarlos y, antes de volver a guardar, se compara.

    def _disk_stamp(self) -> tuple:
        paths = [self.project.path, self.project.catalog_path()] if self.project else []
        return tuple((p.stat().st_mtime_ns, p.stat().st_size) if p and p.is_file() else None
                     for p in paths)

    def _keep_mine(self) -> bool:
        """True si se puede guardar lo de la app: nada ha cambiado fuera o el usuario lo ha
        elegido. False si hay que recargar lo del disco (lo que hay en la app se descarta)."""
        if self.project is None or self._disk_stamp() == self._disk:
            return True
        return self._ask_external_change() == "overwrite"

    def _ask_external_change(self) -> str:
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Warning)
        box.setWindowTitle("El proyecto ha cambiado fuera de la app")
        box.setText(f"«{self.project.path.name}» o el catálogo se han cambiado desde fuera de "
                    "isobuilder mientras la tenías abierta (a mano, desde otra ventana o desde la "
                    "terminal).")
        box.setInformativeText("Cargar lo de fuera descarta lo que hayas cambiado aquí desde la "
                               "última vez que se guardó. Guardar lo de aquí borra los cambios de "
                               "fuera.")
        load = box.addButton("Cargar los cambios de fuera", QMessageBox.AcceptRole)
        box.addButton("Guardar lo de aquí encima", QMessageBox.DestructiveRole)
        box.setDefaultButton(load)
        box.exec()
        return "load" if box.clickedButton() is load else "overwrite"

    def _reload(self, row: int | None = None) -> bool:
        """Vuelve a leer el proyecto del disco y se queda en la página row (o en la actual).
        Devuelve False si lo de fuera tiene un error: open_project ya lo ha avisado y se sigue
        con lo de la app, que se guarda encima como si el usuario lo hubiera elegido."""
        row = self.nav.currentRow() if row is None else row
        if not self.open_project(self.project.path):
            return False
        self.nav.blockSignals(True)
        self.nav.setCurrentRow(row)
        self.nav.blockSignals(False)
        self.stack.setCurrentIndex(row)
        self._refresh_footer(row)
        self._refresh_nav()
        self.saved.setText("Cargados los cambios de fuera ✓")
        return True

    # Tu carpeta de recetas -------------------------------------------------------------------
    # Es tuya, no de una distro: se recuerda entre proyectos y una distro nueva ya la trae, con
    # todos tus programas en la ISO (como al elegirla). Así no hay que volver a buscarla.

    def prefill_own(self, toml: Path) -> None:
        folder = self.settings.value("own_folder", "")
        if not folder or not Path(folder).expanduser().is_dir():
            return
        try:
            project = load_project(toml)
        except ProjectError:
            return
        if project.own_folder or project.is_void:      # en Void todavía no van tus programas
            return
        project.own_folder = folder
        project.own_pkgbuilds = [f"{folder}/{d.name}" for d in project.own_folder_recipes()
                                 if not localrepo.is_library_recipe(d)]
        save_project(project)

    def _remember_own_folder(self) -> None:
        if self.project and self.project.own_folder:
            self.settings.setValue("own_folder", self.project.own_folder)

    def _save_quiet(self) -> bool:
        errors = self.project.validate()
        if errors:
            QMessageBox.warning(self, "Falta algo por rellenar",
                                "Antes de seguir, revisa esto:\n\n" + "\n".join(errors))
            return False
        save_project(self.project)
        self._disk = self._disk_stamp()
        self._remember_own_folder()
        self._show_header()
        self.saved.setText("Guardado automáticamente ✓")
        return True

    def save(self) -> bool:
        if not self.project:
            return False
        if not self._keep_mine() and self._reload():
            return True     # lo del disco ya está cargado: no hay nada que guardar
        for page in self.pages:
            page.store(self.project)
        return self._save_quiet()

    def closeEvent(self, event) -> None:  # noqa: N802
        if self.project:
            self.save()
        super().closeEvent(event)


def _excepthook(exc_type, exc, tb) -> None:
    # PySide6 se traga las excepciones de los slots: que no haya fallos mudos.
    text = "".join(traceback.format_exception(exc_type, exc, tb))
    print(text, file=sys.stderr)
    app = QApplication.instance()
    if app and not getattr(app, "_showing_error", False):
        app._showing_error = True
        try:
            QMessageBox.critical(None, "Algo ha fallado",
                                 "Ha ocurrido un error inesperado. Copia este texto si pides ayuda:\n\n"
                                 + text[-3000:])
        finally:
            app._showing_error = False


def main(argv: list[str] | None = None) -> int:
    app = QApplication(argv or sys.argv)
    app.setApplicationName("isobuilder")
    app.setDesktopFileName("isobuilder")
    app.setStyleSheet(qss.build_qss())
    sys.excepthook = _excepthook
    win = MainWindow()
    win.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
