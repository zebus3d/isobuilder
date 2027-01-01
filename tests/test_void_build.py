"""El builder con base = "void": proyecto, entorno live, void-mklive parcheado y root_helper."""

import importlib.util
import json
import tomllib
from pathlib import Path

import pytest

from isobuilder.core.build import BuildOptions, build, check_environment, steps_for
from isobuilder.core.newproject import create_project
from isobuilder.core.project import ProjectError, load_project
from isobuilder.core.runner import Runner
from isobuilder.core.tomlwrite import project_to_toml
from isobuilder.core.void import live

ROOT_HELPER = Path(__file__).resolve().parent.parent / "builder/isobuilder/root_helper.py"

MKLIVE_SH = """#!/bin/bash
generate_grub_efi_boot() {
    write_entries() {
        write_entry "x" "linux" "$BOOT_CMDLINE" "$dtb"
    }

    write_entries

    for platform in "${PLATFORMS[@]}"; do :; done
}
"""


@pytest.fixture
def void_project(tmp_path):
    return load_project(create_project(tmp_path / "vd", "Mi Void", base="void"))


@pytest.fixture
def fake_mklive(tmp_path):
    src = tmp_path / "void-mklive"
    (src / "grub").mkdir(parents=True)
    (src / "isolinux").mkdir()
    (src / "data").mkdir()
    (src / "mklive.sh").write_text(MKLIVE_SH)
    (src / "grub/grub_void.cfg.pre").write_text("# Set default menu entry\ndefault=linux\ntimeout=15\n")
    (src / "isolinux/isolinux.cfg.in").write_text("LABEL linux\n")
    return src


def helper():
    spec = importlib.util.spec_from_file_location("root_helper", ROOT_HELPER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_project_base_roundtrip(void_project):
    assert void_project.is_void
    text = project_to_toml(void_project)
    assert tomllib.loads(text)["distro"]["base"] == "void"


def test_project_base_default_and_invalid(tmp_path):
    toml = create_project(tmp_path / "a", "Mi Arch")
    assert load_project(toml).base == "arch"
    toml.write_text(toml.read_text().replace('base = "arch"', 'base = "gentoo"'))
    with pytest.raises(ProjectError, match="distro.base"):
        load_project(toml)


def test_ignored_for_void(void_project):
    void_project.aur_packages = ["paru-bin"]
    void_project.own_pkgbuilds = ["~/x"]          # tus programas sí van (ver test_void_own.py)
    void_project.own_remote_url = "https://example.org/repo"
    assert len(void_project.ignored_for_base()) == 2


def test_steps_and_tools():
    assert len(steps_for("void")) == len(steps_for("arch")) == 7
    assert all("archiso" not in p for p in check_environment("void"))


def test_include_dir(void_project, tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "x86_64-repodata").write_text("")
    inc, pkgs, services = live.prepare_include(void_project, repo, void_project.catalog_path(),
                                               plasma_profile=False)
    project_json = json.loads((inc / "etc/isoinstall/project.json").read_text())
    assert project_json["base"] == "void"
    assert (inc / f"opt/{void_project.id}/repo/x86_64-repodata").is_file()
    # El usuario live lo crea mklive al arrancar: su ~/.zlogin, en /etc/skel; nada de /home
    assert (inc / "etc/skel/.zlogin").is_file() and not (inc / "home").exists()
    assert not (inc / "etc/systemd").exists()
    conf = (inc / "etc/sv/agetty-tty1/conf").read_text()
    assert "--autologin $user" in conf and "isoinstall.mode=desktop" in conf
    assert "dbus-run-session startplasma-wayland" in (inc / "usr/local/bin/isoinstall-session").read_text()
    panel = (inc / "usr/local/bin/isoinstall-panel").read_text()
    assert "busctl" not in panel and "dbus-send" in panel
    assert "JetBrainsMono" not in (inc / "etc/xdg/kitty/kitty.conf").read_text()
    assert (inc / "usr/local/bin/isoinstall-launch").stat().st_mode & 0o111
    assert oct((inc / "etc/sudoers.d/10-live").stat().st_mode & 0o777) == "0o440"
    # El catálogo de la ISO ya va con los paquetes de Void
    catalog = tomllib.loads((inc / "etc/isoinstall/catalog.toml").read_text())
    ids = {i["id"] for c in catalog["category"] for i in c["item"]}
    assert "brave" not in ids and "brave-flatpak" in ids
    assert {"isoinstall", "python3-textual", "cage", "kitty", "plasma-desktop", "firefox"} <= set(pkgs)
    assert {"NetworkManager", "plasma-nm"} <= set(pkgs)
    mm = inc / "etc/NetworkManager/NetworkManager.conf"
    assert "wifi.backend=iwd" in mm.read_text()
    assert {"dbus", "iwd", "dhcpcd", "NetworkManager"} <= set(services) and "elogind" not in services
    # dhcpcd no compite con NetworkManager por la IP en el escritorio.
    assert (inc / "etc/sv/dhcpcd/down").is_file()
    conf = (inc / "etc/sv/agetty-tty1/conf").read_text()
    assert 'if [ "${tty}" = "tty1" ]' in conf and "StartServiceByName" in conf


def test_include_without_desktop(void_project, tmp_path):
    void_project.live_desktop = False
    inc, pkgs, services = live.prepare_include(void_project, tmp_path / "norepo", None, False)
    assert "plasma-desktop" not in pkgs
    assert "NetworkManager" not in pkgs and "plasma-nm" not in pkgs
    assert "NetworkManager" not in services
    assert not (inc / "etc/NetworkManager/NetworkManager.conf").exists()
    assert not (inc / "usr/local/bin/isoinstall-session").exists()


def test_prepare_mklive(fake_mklive, tmp_path):
    dest = live.prepare_mklive(fake_mklive, tmp_path / "copy", desktop=True)
    script = (dest / "mklive.sh").read_text()
    assert '"linuxdesktop" "$BOOT_CMDLINE isoinstall.mode=desktop"' in script
    assert "\n    write_entries\n" not in script
    assert "default=linuxdesktop" in (dest / "grub/grub_void.cfg.pre").read_text()
    iso = (dest / "isolinux/isolinux.cfg.in").read_text()
    assert "ONTIMEOUT linuxdesktop" in iso and "isoinstall.mode=desktop" in iso
    assert iso.isascii()
    # El original no se toca
    assert "\n    write_entries\n" in (fake_mklive / "mklive.sh").read_text()


def test_prepare_mklive_without_desktop(fake_mklive, tmp_path):
    dest = live.prepare_mklive(fake_mklive, tmp_path / "copy", desktop=False)
    assert "linuxdesktop" not in (dest / "mklive.sh").read_text()
    assert "default=linux\n" in (dest / "grub/grub_void.cfg.pre").read_text()
    assert "ONTIMEOUT linux\n" in (dest / "isolinux/isolinux.cfg.in").read_text()


def test_prepare_mklive_detects_upstream_change(fake_mklive, tmp_path):
    (fake_mklive / "mklive.sh").write_text("#!/bin/bash\n")
    with pytest.raises(live.MkliveError):
        live.prepare_mklive(fake_mklive, tmp_path / "copy", desktop=True)


def test_dry_run_build(void_project, monkeypatch):
    events = []
    runner = Runner(lambda e: events.append(e), dry_run=True, interactive=False)
    assert build(void_project, opts=BuildOptions(dry_run=True), runner=runner) is None
    commands = [e.text for e in events if e.kind == "command"]
    assert any("xbps-create" in c for c in commands)
    assert any("xbps-rindex" in c for c in commands)
    assert any("root_helper.py mklive" in c for c in commands)
    assert not any(w in c for c in commands for w in ("mkarchiso", "makepkg", "repo-add", "pacman"))
    job = json.loads((void_project.work_dir / "void/mklive.json").read_text())
    args = job["args"]
    assert args[args.index("-I") + 1].endswith("void/include")
    assert args[args.index("-o") + 1].endswith("-x86_64.iso")


def test_root_helper_busca_el_bundle_de_ca(monkeypatch, tmp_path):
    rh = helper()
    bundle = tmp_path / "ca-certificates.crt"
    bundle.write_text("x")
    monkeypatch.setattr(rh, "CA_BUNDLES", (str(tmp_path / "no-existe"), str(bundle)))
    assert rh.ssl_ca_bundle() == str(bundle)
    monkeypatch.setattr(rh, "CA_BUNDLES", (str(tmp_path / "no-existe"),))
    assert rh.ssl_ca_bundle() is None


def test_tools_xbps_env_incluye_bundle_de_ca(monkeypatch, tmp_path):
    from isobuilder.core.void import tools
    bundle = tmp_path / "ca-certificates.crt"
    bundle.write_text("x")
    monkeypatch.setattr(tools, "CA_BUNDLES", (str(bundle),))
    assert tools.xbps_env({"XBPS_ARCH": "x86_64"}) == {"XBPS_ARCH": "x86_64",
                                                       "SSL_CA_CERT_FILE": str(bundle)}
    assert tools.xbps_env({"SSL_CA_CERT_FILE": "/otro"})["SSL_CA_CERT_FILE"] == "/otro"


def test_root_helper_validates_mklive_args(void_project, tmp_path):
    rh = helper()
    work, out = void_project.work_dir, void_project.out_dir
    good = live.mklive_args(void_project, work / "void/include", work / "repo", ["isoinstall", "zsh"],
                            ["dbus"], out / "x.iso", work / "void-tools/xbps-cache", fast=True)
    assert rh.mklive_argv({"args": good}, work.resolve(), out.resolve())
    bad_cases = [["-x", "1"], ["-p", "zsh; rm -rf /"], ["-o", "/etc/passwd.iso"],
                 ["-r", "https://evil.example/current"], ["-T", "a|b"], ["-I", "/etc"],
                 ["-C", "init=/bin/sh;reboot"]]
    for bad in bad_cases:
        with pytest.raises(SystemExit):
            rh.mklive_argv({"args": bad}, work.resolve(), out.resolve())
