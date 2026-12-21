"""Tus programas en las ISOs de Void: void.toml, librerías de PyPI y reempaquetado (core/void/own.py)."""

import shutil
import tomllib
import zipfile
from pathlib import Path

import pytest

from isobuilder.core.build import BuildOptions, build
from isobuilder.core.newproject import create_project
from isobuilder.core.project import load_project
from isobuilder.core.runner import BuildError, Runner
from isobuilder.core.void import own

PKGBUILD = """pkgname={name}
pkgver=1.0
pkgrel=1
pkgdesc="{desc}"
arch=('any')
depends=({deps})
package() {{ :; }}
"""


def recipes(tmp_path: Path) -> Path:
    """Una carpeta de recetas como zebus3d-packages: arch/ y void/."""
    root = tmp_path / "packages"
    for name, deps in (("mi-app", "'python' 'python-milib'"), ("python-milib", "'python'"),
                       ("sin-void", "'qt6-base'")):
        d = root / "arch" / name
        d.mkdir(parents=True)
        (d / "PKGBUILD").write_text(PKGBUILD.format(name=name, desc=f"Prueba {name}", deps=deps))
    (root / "void/mi-app").mkdir(parents=True)
    (root / "void/mi-app/void.toml").write_text(
        '[mi-app]\ndepends = ["python3", "python3-milib"]\n')
    (root / "void/python-milib").mkdir()
    (root / "void/python-milib/void.toml").write_text(
        '[python-milib]\nname = "python3-milib"\ndepends = ["python3", "python3-rueda"]\n')
    (root / "void/python3-rueda").mkdir()
    (root / "void/python3-rueda/void.toml").write_text(
        'pypi = "Rueda"\nversion = "2.0"\nwheel = "rueda-2.0-py2.py3-none-any.whl"\n'
        f'sha256 = "{"0" * 64}"\ndepends = ["python3"]\n')
    (root / "void/python3-suelta").mkdir()        # nadie la necesita: no entra
    (root / "void/python3-suelta/void.toml").write_text(
        'pypi = "Suelta"\nversion = "1"\nwheel = "suelta-1-py3-none-any.whl"\n'
        f'sha256 = "{"1" * 64}"\n')
    return root


def test_plan_adds_libraries_transitively(tmp_path):
    root = recipes(tmp_path)
    plan, skipped = own.plan([root / "arch/mi-app", root / "arch/sin-void"])
    assert [r.names for r in plan] == [["mi-app"], ["python3-milib"], ["python3-rueda"]]
    assert plan[1].arch_src == root / "arch/python-milib"
    assert plan[2].wheel["pypi"] == "Rueda"
    assert skipped == [root / "arch/sin-void"]


def test_void_dir_needs_arch_layout(tmp_path):
    assert own.void_dir(tmp_path / "packages/arch/x") == tmp_path / "packages/void/x"
    assert own.void_dir(tmp_path / "packages/x") is None       # la carpeta plana de antes


@pytest.mark.parametrize("text, msg", [
    ('pypi = "A"\nversion = "1"\nwheel = "a-1-cp314-cp314-linux_x86_64.whl"\nsha256 = "x"\n', "Python puro"),
    ('pypi = "A"\nversion = "1"\nwheel = "a-1-py3-none-any.whl"\n', "sha256"),
    ('[a]\ndepends = "python3"\n', "lista"),
    ('', "vacío"),
])
def test_bad_void_toml(tmp_path, text, msg):
    (tmp_path / "void.toml").write_text(text)
    with pytest.raises(BuildError, match=msg):
        own.load_recipe(tmp_path)


def test_pkg_file_version():
    assert own.pkg_file_version(Path("myprinter-r7.23cb22e-1-x86_64.pkg.tar.zst"), "myprinter") == \
        ("r7.23cb22e_1", "x86_64")
    assert own.pkg_file_version(Path("a-1:2.0_b-3-any.pkg.tar.zst"), "a") == ("1.2.0.b_3", "noarch")
    with pytest.raises(BuildError):          # el extra de la misma receta no es el principal
        own.pkg_file_version(Path("myprinter-ia-r7.23cb22e-1-x86_64.pkg.tar.zst"), "myprinter")


def test_wheel_url():
    w = {"pypi": "PyChromecast", "wheel": "pychromecast-14.1.1-py2.py3-none-any.whl"}
    assert own.wheel_url(w) == ("https://files.pythonhosted.org/packages/py2.py3/P/PyChromecast/"
                                "pychromecast-14.1.1-py2.py3-none-any.whl")


def test_extract_wheel(tmp_path):
    whl = tmp_path / "x-1-py3-none-any.whl"
    with zipfile.ZipFile(whl, "w") as zf:
        zf.writestr("x/__init__.py", "A = 1\n")
        zf.writestr("x-1.dist-info/METADATA", "Name: x\n")
        zf.writestr("x-1.data/purelib/extra.py", "")
        zf.writestr("x-1.data/scripts/x-cli", "#!/bin/sh\n")
        zf.writestr("../fuera.py", "")
    tree = tmp_path / "tree"
    own.extract_wheel(whl, tree, "3.14")
    site = tree / "usr/lib/python3.14/site-packages"
    assert sorted(str(p.relative_to(site)) for p in site.rglob("*") if p.is_file()) == \
        ["extra.py", "x-1.dist-info/METADATA", "x/__init__.py"]
    assert not (tmp_path / "fuera.py").exists()


@pytest.mark.skipif(shutil.which("makepkg") is None, reason="hace falta makepkg")
def test_dry_run_build_with_own_programs(tmp_path):
    root = recipes(tmp_path)
    project = load_project(create_project(tmp_path / "vd", "Mi Void", base="void"))
    project.own_folder = str(root)
    project.own_pkgbuilds = [str(root / "arch/mi-app"), str(root / "arch/sin-void")]
    events = []
    runner = Runner(lambda e: events.append(e), dry_run=True, interactive=False)
    assert build(project, opts=BuildOptions(dry_run=True), runner=runner) is None
    lines = [e.text for e in events if e.kind == "line"]
    assert any("sin-void no tiene versión para Void" in l for l in lines)
    assert any("Librería de PyPI para Void: python3-rueda" in l for l in lines)
    commands = [e.text for e in events if e.kind == "command"]
    assert any("curl" in c and "rueda-2.0-py2.py3-none-any.whl" in c for c in commands)
    # El instalador ofrece el programa con su nombre de Void; las librerías no salen.
    catalog = tomllib.loads((project.work_dir / "void/include/etc/isoinstall/catalog.toml").read_text())
    own_cat = next(c for c in catalog["category"] if c["id"] == "own")
    assert [i["packages"] for i in own_cat["item"]] == [["mi-app"]]


def test_receta_que_se_compila_dentro_de_void(tmp_path):
    from isobuilder.core.void import own
    d = tmp_path / "void" / "visor"
    d.mkdir(parents=True)
    (d / "void.toml").write_text('container = true\nmakedepends = ["cargo", "qt6-base-devel"]\n\n'
                                 '[visor]\ndepends = ["qt6-webengine"]\n')
    rec = own.load_recipe(d)
    assert rec.container and rec.makedepends == ["cargo", "qt6-base-devel"]
    assert [(p.arch_name, p.depends) for p in rec.packages] == [("visor", ["qt6-webengine"])]
    # makedepends sin container no tiene sentido
    (d / "void.toml").write_text('makedepends = ["cargo"]\n[visor]\n')
    import pytest
    from isobuilder.core.runner import BuildError
    with pytest.raises(BuildError):
        own.load_recipe(d)
    # La imagen depende solo de lo que se instala en ella (sin importar el orden)
    assert own.image_tag(["b", "a"]) == own.image_tag(["a", "b", "a"])


def test_version_de_xbps_desde_srcinfo():
    from isobuilder.core.void import own
    info = "pkgbase = visor\n\tpkgver = 0.1.0.r0.g08e5a8e\n\tpkgrel = 2\n\tarch = x86_64\n\npkgname = visor\n"
    assert own.srcinfo_version(info) == ("0.1.0.r0.g08e5a8e_2", "x86_64")
    assert own.srcinfo_version("\tpkgver = 1.0-rc1\n\tpkgrel = 1\n\tepoch = 2\n\tarch = any\n") == \
        ("2.1.0.rc1_1", "noarch")
