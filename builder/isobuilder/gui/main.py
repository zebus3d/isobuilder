"""Ventana principal de isobuilder (PySide6)."""

from __future__ import annotations

import sys
import traceback
from pathlib import Path

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import (QApplication, QFileDialog, QHBoxLayout, QListWidget, QMainWindow,
                               QMessageBox, QStackedWidget, QVBoxLayout, QWidget)

from ..core.project import ProjectError, load_project
from ..core.tomlwrite import save_project
from . import qss
from .pages import BuildPage, PackagesPage, PlasmaPage, ProjectPage, SoftwarePage, TestPage
from .widgets import button, label

NAV_TIPS = {
    "Proyecto": "Nombre de la distro y valores por defecto del instalador.",
    "Paquetes": "Paquetes de AUR para el repo local y extras del entorno live.",
    "Software": "Catálogo que el usuario elige al instalar, con lo recomendado marcado.",
    "Tu Plasma": "Copiar tu escritorio Plasma como escritorio por defecto.",
    "Construir": "Generar la ISO.",
    "Probar": "Arrancar la ISO en QEMU o el instalador en modo demo.",
}


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("isobuilder")
        self.resize(1180, 820)
        self.settings = QSettings("isobuilder", "isobuilder")
        self.project = None

        self.pages = [ProjectPage(), PackagesPage(), SoftwarePage(), PlasmaPage(),
                      BuildPage(self.save), TestPage()]
        self.nav = QListWidget()
        self.nav.setObjectName("Nav")
        self.nav.setFixedWidth(190)
        for page in self.pages:
            self.nav.addItem(page.TITLE)
            self.nav.item(self.nav.count() - 1).setToolTip(NAV_TIPS.get(page.TITLE, ""))
        self.stack = QStackedWidget()
        for page in self.pages:
            self.stack.addWidget(page)
        self.nav.currentRowChanged.connect(self._switch)

        top = QWidget()
        top.setObjectName("TopBar")
        tl = QHBoxLayout(top)
        tl.setContentsMargins(16, 10, 16, 10)
        self.path_label = label("Sin proyecto abierto", "ProjectPath", wrap=False)
        tl.addWidget(self.path_label, 1)
        tl.addWidget(button("Nuevo…", "Crea un proyecto de distro nuevo en una carpeta vacía.",
                            slot=self.new_project))
        tl.addWidget(button("Abrir…", "Abre un proyecto (fichero distro.toml).", slot=self.open_dialog))
        self.save_btn = button("Guardar", "Guarda el proyecto y el catálogo (Ctrl+S).", "Primary", self.save)
        self.save_btn.setShortcut("Ctrl+S")
        tl.addWidget(self.save_btn)

        body = QWidget()
        bl = QHBoxLayout(body)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(0)
        bl.addWidget(self.nav)
        bl.addWidget(self.stack, 1)
        central = QWidget()
        cl = QVBoxLayout(central)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(0)
        cl.addWidget(top)
        cl.addWidget(body, 1)
        self.setCentralWidget(central)
        self._set_enabled(False)

        last = self.settings.value("last_project", "")
        if last and Path(last).is_file():
            self.open_project(Path(last))

    def _set_enabled(self, on: bool) -> None:
        self.nav.setEnabled(on)
        self.stack.setEnabled(on)
        self.save_btn.setEnabled(on)

    def _switch(self, row: int) -> None:
        if self.project:
            current = self.stack.currentWidget()
            current.store(self.project)
            self.pages[row].load(self.project)
        self.stack.setCurrentIndex(row)

    def open_dialog(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Abrir proyecto", str(Path.home()), "Proyecto (*.toml)")
        if path:
            self.open_project(Path(path))

    def open_project(self, path: Path) -> None:
        try:
            self.project = load_project(path)
        except ProjectError as exc:
            QMessageBox.warning(self, "Proyecto no válido", str(exc))
            return
        self.settings.setValue("last_project", str(path))
        self.path_label.setText(f"{self.project.name}  ·  {path}")
        for page in self.pages:
            page.load(self.project)
        self._set_enabled(True)
        self.nav.setCurrentRow(0)

    def new_project(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Carpeta vacía para el proyecto", str(Path.home()))
        if not folder:
            return
        from ..cli import cmd_new

        class Args:
            dir, name = folder, None
        if cmd_new(Args()) == 0:
            self.open_project(Path(folder) / "distro.toml")
        else:
            QMessageBox.warning(self, "No se pudo crear", f"{folder} no está vacía.")

    def save(self) -> bool:
        if not self.project:
            return False
        for page in self.pages:
            page.store(self.project)
        errors = self.project.validate()
        if errors:
            QMessageBox.warning(self, "Revisa el proyecto", "\n".join(errors))
            return False
        save_project(self.project)
        self.path_label.setText(f"{self.project.name}  ·  {self.project.path}")
        self.statusBar().showMessage("Guardado", 3000)
        return True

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
            QMessageBox.critical(None, "Error inesperado", text[-3000:])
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
