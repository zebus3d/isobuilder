"""GUI del builder en offscreen. Los ajustes van a una carpeta temporal (no tocar los del usuario)."""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
PySide6 = pytest.importorskip("PySide6")

from PySide6.QtCore import QSettings, Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from isobuilder.cli import main as cli_main  # noqa: E402
from isobuilder.core.project import load_project  # noqa: E402
from isobuilder.gui import qss  # noqa: E402
from isobuilder.gui.main import MainWindow  # noqa: E402


@pytest.fixture(scope="module")
def app():
    a = QApplication.instance() or QApplication([])
    a.setStyleSheet(qss.build_qss())
    return a


@pytest.fixture
def window(app, tmp_path, monkeypatch):
    QSettings.setDefaultFormat(QSettings.IniFormat)
    QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, str(tmp_path / "settings"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    w = MainWindow()
    yield w
    w.project = None   # que closeEvent no guarde nada
    w.close()


def test_open_edit_save(window, tmp_path):
    assert cli_main(["new", str(tmp_path / "proj"), "--name", "Prueba"]) == 0
    window.open_project(tmp_path / "proj/distro.toml")
    assert window.nav.isEnabled()
    page = window.pages[0]
    page.name.setText("Prueba Dos")
    for row in range(len(window.pages)):
        window.nav.setCurrentRow(row)
        QApplication.processEvents()
        window.grab().save(str(tmp_path / f"page{row}.png"))
    # Software: desmarcar Brave como recomendado
    sw = window.pages[2]
    for i in range(sw.tree.topLevelItemCount()):
        top = sw.tree.topLevelItem(i)
        for j in range(top.childCount()):
            if top.child(j).data(0, Qt.UserRole)[1] == "brave":
                top.child(j).setCheckState(0, Qt.Unchecked)
    window.pages[1].aur.input.setText("yay-bin")
    window.pages[1].aur._add()
    assert window.save()
    p = load_project(tmp_path / "proj/distro.toml")
    assert p.name == "Prueba Dos" and "yay-bin" in p.aur_packages
    from isoinstall.backend.catalog import load_catalog
    assert "brave" not in load_catalog(p.catalog_path()).defaults()


def test_every_control_has_tooltip(window, tmp_path):
    from PySide6.QtWidgets import QCheckBox, QComboBox, QLineEdit, QPushButton
    assert cli_main(["new", str(tmp_path / "p2")]) == 0
    window.open_project(tmp_path / "p2/distro.toml")
    missing = []
    for page in window.pages:
        for cls in (QPushButton, QComboBox, QCheckBox, QLineEdit):
            for w in page.findChildren(cls):
                if not w.toolTip() and not isinstance(w.parent(), QComboBox):
                    missing.append(f"{page.TITLE}: {cls.__name__} {w.text() if hasattr(w, 'text') else ''}")
    assert not missing, missing
