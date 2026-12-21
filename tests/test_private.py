"""Forja, wpsradar (y la librería de Forja) solo para el usuario del autor."""

from pathlib import Path
from unittest import mock

from isobuilder.core.project import Project


def _project(tmp_path: Path) -> Project:
    arch = tmp_path / "recetas" / "arch"
    for name in ("forja", "wpsradar", "python-claude-agent-sdk", "atalaya"):
        (arch / name).mkdir(parents=True)
        (arch / name / "PKGBUILD").write_text("pkgname=x\n")
    p = Project(path=tmp_path / "distro.toml", name="Prueba", id="prueba")
    p.own_folder = str(tmp_path / "recetas")
    p.own_pkgbuilds = [str(arch / n) for n in ("forja", "wpsradar", "atalaya")]
    return p


def test_otro_usuario_no_ve_los_privados(tmp_path):
    p = _project(tmp_path)
    with mock.patch("getpass.getuser", return_value="maria"):
        assert [d.name for d in p.own_pkgbuild_dirs()] == ["atalaya"]
        assert [d.name for d in p.own_folder_recipes()] == ["atalaya"]


def test_el_autor_si(tmp_path):
    p = _project(tmp_path)
    for user in ("zebus", "zebus3d"):
        with mock.patch("getpass.getuser", return_value=user):
            assert {d.name for d in p.own_pkgbuild_dirs()} == {"forja", "wpsradar", "atalaya"}
            assert len(p.own_folder_recipes()) == 4
