"""GUI del builder en offscreen. Ajustes y HOME van a una carpeta temporal (no tocar los del usuario)."""

import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
PySide6 = pytest.importorskip("PySide6")

from PySide6.QtCore import QSettings, Qt  # noqa: E402
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QLineEdit,  # noqa: E402
                               QPushButton, QToolButton)

from isobuilder.core import readiness  # noqa: E402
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
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    settings = QSettings(str(tmp_path / "settings.ini"), QSettings.IniFormat)
    # sin red ni herramientas reales: las comprobaciones son deterministas
    monkeypatch.setattr(readiness, "build_checks", lambda p, online=None: [
        readiness.Check("tools", False, "Faltan herramientas", "x", "install:archiso")])
    w = MainWindow(autoload=False, settings=settings)
    w.resize(1180, 840)
    w.show()
    yield w
    w.project = None   # que closeEvent no guarde nada
    w.close()


def create(window, tmp_path, name="Prueba Española"):
    window.welcome.name.setText(name)
    window.welcome.folder = tmp_path / "proyectos"
    window.welcome._create()
    QApplication.processEvents()
    return tmp_path / "proyectos" / "prueba-espanola" / "distro.toml"


def test_welcome_creates_project_and_guides(window, tmp_path):
    assert window.root.currentWidget() is window.welcome
    assert not window.welcome.create_btn.isEnabled()          # sin nombre no se puede
    toml = create(window, tmp_path)
    assert toml.is_file() and window.project.id == "prueba-espanola"
    assert window.settings.fileName().startswith(str(tmp_path))      # nunca la config real
    assert "Estás editando «Prueba Española»" in window.path_label.text()
    assert window.root.currentIndex() == 1
    assert window.step_label.text() == "Paso 1 de 5"
    assert window.next_btn.text() == "Siguiente: Programas →"
    for row in range(len(window.pages)):
        window.nav.setCurrentRow(row)
        QApplication.processEvents()
        window.grab().save(str(tmp_path / f"page{row}.png"))
    assert window.nav.item(0).text().startswith("✓")
    # la ISO no se puede crear mientras falte algo, y lo dice
    build = window.pages[3]
    QApplication.processEvents()
    for _ in range(50):
        QApplication.processEvents()
        if build.recheck_btn.isEnabled():
            break
    assert not build.build_btn.isEnabled() and "✗" in build.why.text()


def test_edit_and_autosave(window, tmp_path):
    toml = create(window, tmp_path)
    window.pages[0].name.setText("Prueba Dos")
    sw = window.pages[1]
    window.nav.setCurrentRow(1)
    for i in range(sw.tree.topLevelItemCount()):
        top = sw.tree.topLevelItem(i)
        for j in range(top.childCount()):
            if top.child(j).data(0, Qt.UserRole)[1] == "brave":
                top.child(j).setCheckState(0, Qt.Unchecked)
    adv = window.pages[5]
    adv.aur.input.setText("yay-bin")
    adv.aur._add()
    window.nav.setCurrentRow(2)                    # cambiar de paso guarda solo
    p = load_project(toml)
    assert p.name == "Prueba Dos"
    from isoinstall.backend.catalog import load_catalog
    assert "brave" not in load_catalog(p.catalog_path()).defaults()
    assert window.save() and "yay-bin" in load_project(toml).aur_packages


def test_every_control_has_tooltip(window, tmp_path):
    create(window, tmp_path)
    missing = []
    for owner in [window.welcome, *window.pages]:
        for cls in (QPushButton, QComboBox, QCheckBox, QLineEdit, QToolButton):
            for w in owner.findChildren(cls):
                if isinstance(w.parent(), QComboBox) or type(w).__name__ == "QLineEdit" and \
                        isinstance(w.parent(), QComboBox):
                    continue
                if not w.toolTip() and w.isVisibleTo(owner) is not None and w.objectName() != "qt_scrollarea":
                    if hasattr(w, "text") and not w.text() and cls is QPushButton:
                        continue           # botón de arreglo aún sin usar (se rellena al comprobar)
                    missing.append(f"{type(owner).__name__}: {cls.__name__} {getattr(w, 'text', lambda: '')()}")
    assert not missing, missing


def test_hostinfo_and_make_id(tmp_path):
    from isobuilder.core import hostinfo
    from isobuilder.core.project import make_id
    etc = tmp_path / "etc"
    (etc).mkdir()
    (etc / "locale.conf").write_text("LANG=es_PY.UTF-8\n")
    (etc / "vconsole.conf").write_text("KEYMAP=es\nXKBLAYOUT=es,us\n")
    os.symlink("/usr/share/zoneinfo/Europe/Madrid", etc / "localtime")
    h = hostinfo.detect(etc)
    assert (h.locale, h.keymap, h.xkb_layout, h.timezone) == ("es_PY.UTF-8", "es", "es", "Europe/Madrid")
    if Path("/usr/share/zoneinfo/zone.tab").exists():
        assert h.mirror_country == "Spain"
    assert make_id("Mi Distro Española") == "mi-distro-espanola" and make_id("123") == "d123"


def test_add_own_pkgbuilds_folder(window, tmp_path):
    toml = create(window, tmp_path)
    adv = window.pages[5]
    window.nav.setCurrentRow(5)
    recetas = tmp_path / "recetas"
    for name in ("uno", "dos"):
        (recetas / name).mkdir(parents=True)
        (recetas / name / "PKGBUILD").write_text("pkgname=x\n")
    (recetas / "sin-receta").mkdir()
    assert adv.add_own_folder(recetas) == [str(recetas / "dos"), str(recetas / "uno")]
    assert adv.add_own_folder(recetas / "uno") == []           # sin repetir
    adv.add_own_folder(recetas / "sin-receta")
    assert not adv.own_error.isHidden()
    window.nav.setCurrentRow(1)
    assert load_project(toml).own_pkgbuilds == [str(recetas / "dos"), str(recetas / "uno")]
