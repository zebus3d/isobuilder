"""El tema de Plasma de la distro ([theme]): paquete, perfil del instalador y sesión live."""

import json
import tomllib

import pytest

from isobuilder.core import localrepo, theme
from isobuilder.core.newproject import create_project
from isobuilder.core.profile import _installer_data
from isobuilder.core.project import ProjectError, load_project
from isobuilder.core.tomlwrite import save_project
from isobuilder.core.void import live
from isoinstall.backend.desktop import builtin_dir, load_profiles


def themed(tmp_path, base="void"):
    path = create_project(tmp_path / "td", "Mi Distro", base=base)
    res = tmp_path / "td/theme"
    (res / "Punteros/cursors").mkdir(parents=True)
    (res / "Punteros/cursors/default").write_bytes(b"Xcur")
    (res / "Punteros/cursors/arrow").symlink_to("default")
    (res / "Marco").mkdir()
    (res / "iconos").mkdir()
    (res / "iconos/index.theme").write_text("[Icon Theme]\nName=Iconos\nInherits=padre,breeze-dark,no-esta\n")
    for name, inherits in (("padre", "iconos,hicolor"), ("breeze-dark", "hicolor"), ("otro", "")):
        (res / name).mkdir()
        (res / name / "index.theme").write_text(f"[Icon Theme]\nInherits={inherits}\n")
    (res / "Marco/Marcorc").write_text("[General]\n")
    (res / "Mio.colors").write_text("[General]\nName=Mio\n")
    p = load_project(path)
    p.theme_colors, p.theme_cursors = "theme/Mio.colors", "theme/Punteros"
    p.theme_icons = "theme/iconos"
    p.theme_decoration, p.theme_borders = "theme/Marco", "None"
    save_project(p)                                  # guardar desde la aplicación no lo pierde
    return load_project(path)


def test_theme_package_tree(tmp_path):
    p = themed(tmp_path)
    share = theme.prepare_tree(p, tmp_path / "tree") / "usr/share"
    assert (share / "color-schemes/Mio.colors").is_file()
    assert (share / "icons/Punteros/cursors/arrow").is_symlink()
    # con los temas de los que hereda, menos los del sistema
    assert sorted(d.name for d in (share / "icons").iterdir()) == ["Punteros", "iconos", "padre"]
    assert (share / "aurorae/themes/Marco/Marcorc").is_file()
    lnf = share / "plasma/look-and-feel" / theme.theme_id(p)
    assert json.loads((lnf / "metadata.json").read_text())["KPlugin"]["Id"] == theme.theme_id(p)
    text = (lnf / "contents/defaults").read_text()
    for line in ("ColorScheme=Mio", "cursorTheme=Punteros", "theme=__aurorae__svg__Marco", "BorderSize=None",
                 "Theme=iconos", "widgetStyle=Breeze"):
        assert line in text
    p.theme_decoration = p.theme_icons = ""
    assert "Theme=breeze-dark" in theme.defaults(p)
    assert "library=org.kde.breeze\n" in theme.defaults(p) and "aurorae" not in theme.depends(p)


@pytest.mark.parametrize("base", ["arch", "void"])
def test_installer_and_live_use_the_theme(tmp_path, base):
    p = themed(tmp_path, base)
    air = tmp_path / "air"
    _installer_data(air, p, None, True, [])
    profiles = load_profiles([builtin_dir(base), air / "etc/isoinstall/profiles"], base=base)
    original = load_profiles([builtin_dir(base)], base=base)["plasma"]
    for pid in ("plasma", f"{p.id}-plasma"):         # «Tu Plasma» lo hereda
        assert profiles[pid].look_and_feel == theme.theme_id(p)
        assert theme.package_name(p) in profiles[pid].packages
        assert set(original.packages) <= set(profiles[pid].packages)
    assert profiles["plasma"].display_manager == original.display_manager
    if base == "void":
        inc, pkgs, _ = live.prepare_include(p, tmp_path / "norepo", None, False)
        assert theme.package_name(p) in pkgs
        assert f"-a {theme.theme_id(p)} " in (inc / "usr/local/bin/isoinstall-session").read_text()


def test_theme_pkgbuild(tmp_path):
    p = themed(tmp_path, "arch")
    pkg = localrepo.prepare_theme_pkg(tmp_path / "work", p)
    text = (pkg / "PKGBUILD").read_text()
    assert f"pkgname={p.id}-theme" in text and "aurorae" in text
    assert (pkg / "tree/usr/share/color-schemes/Mio.colors").is_file()


def test_bad_theme_paths(tmp_path):
    p = themed(tmp_path)
    p.theme_cursors, p.theme_borders = "theme/Marco", "Ninguno"
    save_project(p)
    with pytest.raises(ProjectError, match="(?s)theme.cursors.*theme.borders"):
        load_project(p.path)


def test_without_theme_everything_stays_breeze(tmp_path):
    p = load_project(create_project(tmp_path / "td", "X"))
    assert not p.has_theme and theme.theme_id(p) == "org.kde.breezedark.desktop"
    assert "theme" in tomllib.loads(p.path.read_text())
    _installer_data(tmp_path / "air", p, None, False, [])
    assert not (tmp_path / "air/etc/isoinstall/profiles").exists()
