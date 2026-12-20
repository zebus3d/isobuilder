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
                top.child(j).setCheckState(sw.DEFAULT, Qt.Unchecked)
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


def test_programs_tree_with_own_recipes(window, tmp_path):
    """Un solo árbol: primero tus programas y luego el catálogo, todos con «En el instalador» y
    «Marcado de serie»."""
    toml = create(window, tmp_path)
    page = window.pages[1]
    window.nav.setCurrentRow(1)
    top = page.tree.topLevelItem(0)
    assert top.text(0) == "Programas de Prueba Española" and top.child(0).text(0).startswith("¿Tienes")
    assert page.choose_btn.objectName() == "Primary"          # sin carpeta: el botón destaca
    recetas = tmp_path / "recetas"
    for name, desc in (("primera", "La primera"), ("segunda", "La segunda"), ("python-lib", "Librería")):
        (recetas / name).mkdir(parents=True)
        (recetas / name / "PKGBUILD").write_text(f'pkgname={name}\npkgdesc="{desc}"\n')
    (recetas / "sin-receta").mkdir()
    assert not page.set_folder(recetas / "sin-receta")       # sin recetas dentro: error visible
    assert not page.error.isHidden()
    assert page.set_folder(recetas / "primera")              # una receta suelta: vale su carpeta
    own = page.rows("own")
    assert [(r.text(page.NAME), r.text(page.DESC)) for r in own] == [("Primera", "La primera"),
                                                                     ("Segunda", "La segunda")]
    assert page.choose_btn.objectName() == ""
    own[1].setCheckState(page.OFFER, Qt.Unchecked)            # la ISO, sin «segunda»
    assert own[1].text(page.DEFAULT) == "(no se ofrece)"
    own[0].setCheckState(page.DEFAULT, Qt.Unchecked)          # «primera» va, pero sin marcar
    brave = next(r for r in page.rows("item") if r.data(page.NAME, Qt.UserRole)[1] == "brave")
    brave.setCheckState(page.OFFER, Qt.Unchecked)             # Brave fuera del instalador
    window.nav.setCurrentRow(0)
    saved = load_project(toml)
    assert saved.own_folder == str(recetas) and saved.own_pkgbuilds == [str(recetas / "primera")]
    assert saved.own_not_default == [str(recetas / "primera")]
    from isoinstall.backend.catalog import load_catalog
    cat = load_catalog(saved.catalog_path())
    assert cat.item("brave").hidden and "brave" not in cat.offered().defaults()
    assert "brave-bin" not in cat.aur_packages()              # ni se compila
    window.nav.setCurrentRow(1)                               # al volver, todo sigue igual
    assert [(r.checkState(page.OFFER), r.checkState(page.DEFAULT)) for r in page.rows("own")] == [
        (Qt.Checked, Qt.Unchecked), (Qt.Unchecked, Qt.Checked)]


def test_external_changes_are_not_overwritten(window, tmp_path, monkeypatch):
    """Si distro.toml cambia fuera de la app, guardar no lo pisa sin preguntar."""
    toml = create(window, tmp_path)
    text = toml.read_text()
    assert text.count('name = "Prueba Española"') == 1
    toml.write_text(text.replace('name = "Prueba Española"', 'name = "Cambiada Fuera"'))
    asked = []
    monkeypatch.setattr(window, "_ask_external_change", lambda: asked.append(1) or "load")
    window.nav.setCurrentRow(2)
    assert asked and window.project.name == "Cambiada Fuera"      # se carga lo de fuera
    assert "Cambiada Fuera" in toml.read_text() and window.nav.currentRow() == 2
    asked.clear()
    window.nav.setCurrentRow(1)                              # ya está al día: no pregunta
    assert not asked
    toml.write_text(toml.read_text().replace("Cambiada Fuera", "Otra Vez Fuera"))
    monkeypatch.setattr(window, "_ask_external_change", lambda: "overwrite")
    assert window.save() and load_project(toml).name == "Cambiada Fuera"   # el usuario eligió lo suyo


def test_new_project_remembers_recipes_folder(window, tmp_path):
    """Tu carpeta de recetas se recuerda: una distro nueva ya la trae, con tus programas."""
    recetas = tmp_path / "recetas"
    for name in ("primera", "python-lib"):
        (recetas / name).mkdir(parents=True)
        (recetas / name / "PKGBUILD").write_text(f'pkgname={name}\npkgdesc="x"\n')
    window.settings.setValue("own_folder", str(recetas))
    toml = create(window, tmp_path)
    saved = load_project(toml)
    assert saved.own_folder == str(recetas)
    assert saved.own_pkgbuilds == [str(recetas / "primera")]      # la librería entra sola al crear
    assert window.pages[1].choose_btn.objectName() == ""          # con carpeta, botón normal


def test_own_folder_with_arch_and_void(window, tmp_path):
    """Una carpeta como zebus3d-packages: las recetas en arch/ y lo de Void en void/. Vale elegir
    la carpeta, arch/ o una receta suelta: se guarda la de encima."""
    create(window, tmp_path)
    page = window.pages[1]
    window.nav.setCurrentRow(1)
    pk = tmp_path / "paquetes"
    for name in ("uno", "dos"):
        (pk / "arch" / name).mkdir(parents=True)
        (pk / "arch" / name / "PKGBUILD").write_text(f'pkgname={name}\npkgdesc="{name}"\n')
    (pk / "void" / "uno").mkdir(parents=True)
    for chosen in (pk, pk / "arch", pk / "arch" / "uno"):
        assert page.set_folder(chosen)
        assert page.folder.endswith("paquetes")
        assert [r.text(page.DESC) for r in page.rows("own")] == ["dos", "uno"]
