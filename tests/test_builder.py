import json
import os
import re
from pathlib import Path

import pytest

from isobuilder.cli import main as cli_main, vm_command
from isobuilder.core import localrepo
from isobuilder.core.build import aur_wanted
from isobuilder.core.localrepo import AurPackage, resolve_aur
from isobuilder.core.plasma import capture_plasma
from isobuilder.core.profile import RELENG, generate_profile
from isobuilder.core.project import ProjectError, load_project
from isobuilder.core.runner import BuildError, Runner

PROFILEDEF = '''#!/usr/bin/env bash
iso_name="archlinux"
iso_label="ARCH_$(date +%Y%m)"
iso_publisher="Arch Linux <https://archlinux.org>"
iso_application="Arch Linux Live/Rescue DVD"
iso_version="$(date +%Y.%m.%d)"
install_dir="arch"
file_permissions=(
  ["/etc/shadow"]="0:0:400"
)
'''


@pytest.fixture
def releng(tmp_path):
    r = tmp_path / "releng"
    (r / "airootfs/root").mkdir(parents=True)
    (r / "airootfs/root/.zlogin").write_text("~/.automated_script.sh\n")
    (r / "efiboot/loader/entries").mkdir(parents=True)
    (r / "efiboot/loader/entries/01-archiso-linux.conf").write_text(
        "title    Arch Linux install medium (%ARCH%, UEFI)\n")
    (r / "grub").mkdir()
    (r / "grub/grub.cfg").write_text('menuentry "Arch Linux install medium (x)" {}\n')
    (r / "syslinux").mkdir()
    (r / "syslinux/archiso_head.cfg").write_text("MENU TITLE Arch Linux\n")
    (r / "profiledef.sh").write_text(PROFILEDEF)
    (r / "packages.x86_64").write_text("base\nlinux\nzsh\n")
    (r / "pacman.conf").write_text("[options]\n\n[core]\nInclude = /etc/pacman.d/mirrorlist\n")
    return r


@pytest.fixture
def project(tmp_path):
    assert cli_main(["new", str(tmp_path / "proj"), "--name", "Mi Distro"]) == 0
    return load_project(tmp_path / "proj/distro.toml")


def test_new_project_loads(project):
    assert project.id == "proj" and project.name == "Mi Distro"
    assert project.installer_defaults["desktop"] == "proj-plasma"
    assert project.catalog_path().is_file()


def test_invalid_project(tmp_path):
    f = tmp_path / "x.toml"
    f.write_text('[distro]\nid = "Mal Id"\n')
    with pytest.raises(ProjectError):
        load_project(f)


def test_aur_wanted_includes_brave_and_nvidia(project):
    names = aur_wanted(project)
    assert "brave-bin" in names and "yay-bin" in names and "paru-bin" not in names
    assert "nvidia-580xx-dkms" in names and "nvidia-470xx-utils" in names


def test_generate_profile(project, releng, tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "proj.db.tar.zst").write_text("db")
    prof = generate_profile(project, repo, releng=releng, catalog_src=project.catalog_path(),
                            plasma_profile=True)
    pdef = (prof / "profiledef.sh").read_text()
    assert 'iso_name="proj"' in pdef and 'iso_application="Mi Distro live / instalador"' in pdef
    assert '["/usr/local/bin/isoinstall-launch"]="0:0:755"' in pdef
    pkgs = (prof / "packages.x86_64").read_text().split()
    assert pkgs[:3] == ["base", "linux", "zsh"] and "isoinstall" in pkgs and "kitty" in pkgs
    assert f"Server = file://{repo}" in (prof / "pacman.conf").read_text()
    air = prof / "airootfs"
    assert "Server = file:///opt/proj/repo" in (air / "etc/pacman.conf").read_text()
    assert (air / "opt/proj/repo/proj.db.tar.zst").is_file()
    data = json.loads((air / "etc/isoinstall/project.json").read_text())
    assert data["distro_name"] == "Mi Distro" and data["defaults"]["desktop"] == "proj-plasma"
    assert 'packages = ["proj-plasma-config"]' in (air / "etc/isoinstall/profiles/proj-plasma.toml").read_text()
    launch = (air / "usr/local/bin/isoinstall-launch").read_text()
    assert 'XKB_DEFAULT_LAYOUT="es"' in launch and "@" not in launch.replace("$@", "")
    zlogin = (air / "root/.zlogin").read_text()
    assert zlogin.startswith("~/.automated_script.sh") and "isoinstall-launch" in zlogin
    assert "Instalar Mi Distro" in (prof / "efiboot/loader/entries/01-archiso-linux.conf").read_text()
    assert "MENU TITLE Mi Distro" in (prof / "syslinux/archiso_head.cfg").read_text()
    assert (releng / "profiledef.sh").read_text() == PROFILEDEF  # el original, intacto


def test_profile_without_plasma_falls_back(project, releng, tmp_path):
    prof = generate_profile(project, tmp_path / "norepo", releng=releng, plasma_profile=False)
    data = json.loads((prof / "airootfs/etc/isoinstall/project.json").read_text())
    assert data["defaults"]["desktop"] == "plasma"


def test_live_desktop_mode(project, releng, tmp_path):
    """Por defecto la ISO lleva también el modo live con Plasma (usuario «live», instalador en
    una ventana); la entrada de arranque normal sigue entrando como root a pantalla completa."""
    project.installer_defaults["locale"] = "es_ES.UTF-8"
    prof = generate_profile(project, tmp_path / "norepo", releng=releng, plasma_profile=True)
    air = prof / "airootfs"
    pkgs = (prof / "packages.x86_64").read_text().split()
    assert {"plasma-desktop", "dolphin", "kio-admin", "proj-plasma-config"} <= set(pkgs)
    # Wi-Fi desde Plasma en el live: NetworkManager + applet, con iwd como backend.
    assert {"networkmanager", "plasma-nm"} <= set(pkgs)
    nm_conf = (air / "etc/NetworkManager/NetworkManager.conf").read_text()
    assert "wifi.backend=iwd" in nm_conf
    nm_wants = air / "etc/systemd/system/multi-user.target.wants/NetworkManager.service"
    assert nm_wants.is_symlink() and nm_wants.readlink() == Path("/usr/lib/systemd/system/NetworkManager.service")
    assert not (air / "etc/systemd/system/multi-user.target.wants/systemd-networkd.service").exists()
    assert "live:x:1000:1000:Live:/home/live:/usr/bin/zsh" in (air / "etc/passwd").read_text()
    assert (air / "etc/group").read_text().splitlines()[0] == "root:x:0:root"
    assert "isoinstall-getty" in (air / "etc/systemd/system/getty@tty1.service.d/autologin.conf").read_text()
    getty = (air / "usr/local/bin/isoinstall-getty").read_text()
    assert "user=root" in getty and "isoinstall.mode=desktop" in getty and "user=live" in getty
    assert "isoinstall-launch" in (air / "root/.zlogin").read_text()
    assert {"gparted", "xorg-xhost"} <= set(pkgs)
    # Sin catálogo: Firefox en la barra en vez de Discover (que no está en el live).
    assert "firefox" in pkgs
    panel = (air / "usr/local/bin/isoinstall-panel").read_text()
    assert "applications:firefox.desktop" in panel and "discover" not in panel.split("script=")[1]
    assert '["/usr/local/bin/isoinstall-panel"]="0:0:755"' in (prof / "profiledef.sh").read_text()
    assert "NOPASSWD" in (air / "etc/sudoers.d/10-live").read_text()
    pdef = (prof / "profiledef.sh").read_text()
    assert '["/etc/sudoers.d/10-live"]="0:0:440"' in pdef
    assert '["/usr/local/bin/isoinstall-window"]="0:0:755"' in pdef
    window = (air / "usr/local/bin/isoinstall-window").read_text()
    assert "Instalar Mi Distro" in window and "@DISTRO" not in window
    assert "isoinstall-session" in (air / "home/live/.zlogin").read_text()
    assert "org.kde.breezedark.desktop" in (air / "usr/local/bin/isoinstall-session").read_text()
    assert (air / "etc/locale.gen").read_text() == "es_ES.UTF-8 UTF-8\n"
    assert "remove from airootfs" in (air / "etc/pacman.d/hooks/40-isobuilder-locale-gen.hook").read_text()
    assert (air / "etc/xdg/kitty/kitty.conf").is_file()


def test_live_browser_follows_catalog(tmp_path):
    """El navegador del live es el que el catálogo marca de serie (Brave en el de ejemplo)."""
    from isobuilder.core.profile import live_browser
    from isoinstall.backend.catalog import BUILTIN_FILE
    pkgs, desktop, mimes = live_browser(BUILTIN_FILE)
    assert pkgs == ["brave-bin"] and desktop == "brave-browser.desktop"
    assert mimes["text/html"] == "brave-browser.desktop"
    assert live_browser(tmp_path / "no-existe.toml")[:2] == (["firefox"], "firefox.desktop")
    # --skip-aur: Brave (AUR) no está compilado; el primero de los repos (Firefox)
    pkgs, desktop, _ = live_browser(BUILTIN_FILE, allow_aur=False)
    assert pkgs == ["firefox"] and desktop == "firefox.desktop"


def test_without_live_desktop(project, releng, tmp_path):
    """desktop = false: solo el instalador a pantalla completa, como antes."""
    project.live_desktop = False
    prof = generate_profile(project, tmp_path / "norepo", releng=releng, plasma_profile=True)
    air = prof / "airootfs"
    assert "plasma-desktop" not in (prof / "packages.x86_64").read_text().split()
    assert not (air / "home/live").exists() and not (air / "etc/sudoers.d").exists()
    assert not (prof / "efiboot/loader/entries/00-isobuilder-desktop.conf").exists()


@pytest.mark.skipif(not RELENG.is_dir(), reason="sin archiso instalado")
def test_fast_compression_on_real_releng(project, tmp_path):
    """--fast cambia la compresión del squashfs de xz a zstd; sin él, la de releng (xz)."""
    normal = (generate_profile(project, tmp_path / "norepo") / "profiledef.sh").read_text()
    assert "'-comp' 'xz'" in normal
    fast = (generate_profile(project, tmp_path / "norepo", fast_compression=True)
            / "profiledef.sh").read_text()
    assert "'-comp' 'zstd'" in fast and "'-comp' 'xz'" not in fast
    assert fast.count("airootfs_image_tool_options=") == 1


@pytest.mark.skipif(not RELENG.is_dir(), reason="sin archiso instalado")
def test_desktop_boot_entries_on_real_releng(project, tmp_path):
    """Contra el releng de verdad: la entrada «live con escritorio» va la primera y por defecto,
    con el parámetro que lee isoinstall-getty, en UEFI, GRUB y BIOS."""
    prof = generate_profile(project, tmp_path / "norepo")
    uefi = (prof / "efiboot/loader/entries/00-isobuilder-desktop.conf").read_text()
    assert "Mi Distro live con escritorio" in uefi and "isoinstall.mode=desktop" in uefi
    for cfg in ("grub/grub.cfg", "grub/loopback.cfg", "syslinux/archiso_sys-linux.cfg"):
        text = (prof / cfg).read_text()
        assert text.index("Mi Distro live con escritorio") < text.index("Instalar Mi Distro"), cfg
        assert text.count("isoinstall.mode=desktop") == 1, cfg
    for cfg in ("grub/grub.cfg", "grub/loopback.cfg"):
        assert "default=archlinux-desktop" in (prof / cfg).read_text(), cfg
    assert "DEFAULT archdesktop" in (prof / "syslinux/archiso_sys.cfg").read_text()
    assert "default 00-isobuilder-desktop.conf" in (prof / "efiboot/loader/loader.conf").read_text()


def fake_info(db):
    def info(names):
        return {n: db[n] for n in names if n in db}
    return info


def test_resolve_aur_orders_dependencies():
    db = {"a": AurPackage("a", "a-base", "1", depends=["b", "glibc"], makedepends=["cmake"]),
          "b": AurPackage("b", "b-base", "1", depends=["glibc"])}
    plan = resolve_aur(["a"], info=fake_info(db), official=lambda n: n in {"glibc", "cmake"})
    assert plan.bases == ["b-base", "a-base"] and plan.official_deps == ["cmake"]


def test_resolve_aur_missing():
    with pytest.raises(BuildError, match="No están en AUR"):
        resolve_aur(["nada"], info=fake_info({}), official=lambda n: False)


def test_dep_name():
    assert localrepo.dep_name("libfoo>=1.2") == "libfoo" and localrepo.dep_name("sh") == "sh"


def test_capture_plasma(tmp_path):
    home = tmp_path / "home/ana"
    (home / ".config/kdedefaults").mkdir(parents=True)
    (home / "Imágenes").mkdir()
    (home / "Imágenes/fondo.png").write_bytes(b"PNG")
    (home / ".config/plasma-org.kde.plasma.desktop-appletsrc").write_text(
        f"[Wallpaper]\nImage=file://{home}/Imágenes/fondo.png\nOther={home}/no-existe\n")
    (home / ".config/kwalletrc").write_text("secreto")
    (home / ".config/kdeglobals").write_text("[General]\nColorScheme=BreezeDark\n")
    (home / ".config/kdedefaults/package").write_text("org.kde.breezedark.desktop")
    (home / ".local/share/color-schemes").mkdir(parents=True)
    (home / ".local/share/color-schemes/Mio.colors").write_text("[General]\n")
    dest = tmp_path / "proj/plasma"
    report = capture_plasma(home, dest, "proj")
    applets = (dest / "skel/.config/plasma-org.kde.plasma.desktop-appletsrc").read_text()
    assert "Image=file:///usr/share/proj/home/Imágenes/fondo.png" in applets
    assert (dest / "assets/home/Imágenes/fondo.png").read_bytes() == b"PNG"
    assert "~/no-existe" in report.unresolved
    assert not (dest / "skel/.config/kwalletrc").exists()
    assert (dest / "skel/.local/share/color-schemes/Mio.colors").is_file()
    assert (dest / "skel/.config/kdedefaults/package").is_file()


def test_vm_command_uefi_and_bios(tmp_path):
    uefi = vm_command(tmp_path / "a.iso", tmp_path / "d.qcow2", bios=False, gl=True)
    assert any("OVMF_CODE" in a for a in uefi) and "virtio-vga-gl" in uefi
    bios = vm_command(tmp_path / "a.iso", tmp_path / "d.qcow2", bios=True, gl=False)
    assert not any("OVMF" in a for a in bios) and "std" in bios


def test_isoinstall_pkgbuild(tmp_path):
    import isoinstall
    from pathlib import Path
    pkg = localrepo.prepare_isoinstall_pkg(tmp_path, Path(isoinstall.__file__).parent, "0.1.0", "X")
    text = (pkg / "PKGBUILD").read_text()
    assert "pkgver=0.1.0" in text and "python-textual" in text
    assert (pkg / "isoinstall/app.py").is_file() and not list(pkg.rglob("__pycache__"))


def test_project_and_catalog_roundtrip(project):
    import tomllib
    from isoinstall.backend.catalog import load_catalog, parse_catalog
    from isobuilder.core.tomlwrite import catalog_to_toml, save_project
    project.name = 'Distro "con" comillas'
    project.aur_packages = ["foo-bin", "brave-bin"]
    save_project(project)
    again = load_project(project.path)
    assert again.name == project.name and again.aur_packages == ["foo-bin", "brave-bin"]
    assert again.installer_defaults == project.installer_defaults
    cat = load_catalog(project.catalog_path())
    back = parse_catalog(tomllib.loads(catalog_to_toml(cat)))
    assert [i.id for i in back.items()] == [i.id for i in cat.items()]
    assert back.item("brave").mime_defaults == cat.item("brave").mime_defaults
    assert back.item("steam").repos == ["multilib"] and back.item("brave").aur


def test_new_project_defaults_are_spain(tmp_path):
    from isobuilder.core.hostinfo import HostLocale
    from isobuilder.core.newproject import create_project
    host = HostLocale(locale="es_PY.UTF-8", keymap="la-latin1", xkb_layout="latam",
                      timezone="America/Asuncion")
    p = load_project(create_project(tmp_path / "d", "Mi Distro", host))
    assert (p.live_keymap, p.live_xkb_layout) == ("es", "es")
    assert p.installer_defaults["keymap"] == "es" and p.installer_defaults["xkb_layout"] == "es"
    assert p.installer_defaults["locale"] == "es_ES.UTF-8"
    assert p.installer_defaults["timezone"] == "Europe/Madrid"
    assert p.installer_defaults["mirror_country"] == "Spain"


MINI_PKGBUILD = '''pkgname={name}
pkgver=1
pkgrel=1
pkgdesc="{desc}"
arch=('any')
license=('MIT')
package() {{ :; }}
'''


def test_own_pkgbuilds_go_in_the_iso_checked(project, releng, tmp_path):
    from isoinstall.backend.catalog import load_catalog
    from isobuilder.core.tomlwrite import save_project
    recetas = tmp_path / "pkgbuilds"
    for name, desc in (("miapp", 'Mi «app» de fotos'), ("python-milib", "Librería")):
        (recetas / name).mkdir(parents=True)
        (recetas / name / "PKGBUILD").write_text(MINI_PKGBUILD.format(name=name, desc=desc))
    # Receta con dos paquetes: el segundo es un extra opcional (desmarcado).
    (recetas / "miapp" / "PKGBUILD").write_text(
        MINI_PKGBUILD.format(name="(miapp miapp-ia)", desc='Mi «app» de fotos')
        .replace("package() { :; }", "")
        + 'package_miapp() { :; }\npackage_miapp-ia() { pkgdesc="IA opcional"; }\n')
    project.own_pkgbuilds = [str(recetas / "miapp"), str(recetas / "python-milib")]
    save_project(project)
    again = load_project(project.path)
    assert again.own_pkgbuild_dirs() == [recetas / "miapp", recetas / "python-milib"]

    progs = [p for d in again.own_pkgbuild_dirs() for p in localrepo.srcinfo(d)]
    assert [(p.name, p.description, p.main) for p in progs] == [
        ("miapp", 'Mi «app» de fotos', True), ("miapp-ia", "IA opcional", False),
        ("python-milib", "Librería", True)]
    programs = [p for p in progs if localrepo.is_program(p)]    # la librería no se elige
    assert [p.name for p in programs] == ["miapp", "miapp-ia"]

    # Se copia a work/ (makepkg reescribe el PKGBUILD) sin tocar el original.
    copy = localrepo.prepare_own_pkg(tmp_path / "work", recetas / "miapp")
    assert (copy / "PKGBUILD").read_text() == (recetas / "miapp/PKGBUILD").read_text()

    repo = tmp_path / "repo"
    repo.mkdir()
    prof = generate_profile(again, repo, releng=releng, catalog_src=again.catalog_path(),
                            own_programs=programs)
    cat = load_catalog(prof / "airootfs/etc/isoinstall/catalog.toml")
    item = cat.item("miapp")
    assert item.default and item.packages == ["miapp"] and item.description == 'Mi «app» de fotos'
    assert not cat.item("miapp-ia").default                   # el extra, a elegir
    own = cat.categories[0]                                   # lo propio, lo primero
    assert own.id == "own" and own.name == f"Programas de {again.name}"
    assert [i.name for i in own.items] == ["Miapp", "Miapp IA"]
    assert "brave" in cat.defaults()                          # el resto del catálogo, igual


def test_own_pkgbuild_missing_is_an_error(project, tmp_path):
    project.own_pkgbuilds = [str(tmp_path / "no-existe")]
    assert any("No hay PKGBUILD" in e for e in project.validate())


def test_vm_in_libvirt_session():
    """La VM de prueba va en qemu:///session (corre como el usuario, lee su /home) y sale en
    virt-manager; UEFI sin Secure Boot (la ISO no está firmada) y la ISO primero al arrancar."""
    from pathlib import Path
    from isobuilder.core import vm
    cmd = vm.virt_install_command("isobuilder-x", Path("/h/x.iso"), Path("/h/t.qcow2"), bios=False, gl=True)
    assert cmd[:3] == ["virt-install", "--connect", "qemu:///session"] and "--import" in cmd
    assert "path=/h/x.iso,device=cdrom,readonly=on,boot.order=1" in cmd
    assert any("secure-boot,firmware.feature0.enabled=no" in c for c in cmd)
    bios = vm.virt_install_command("isobuilder-x", Path("/h/x.iso"), Path("/h/t.qcow2"), bios=True, gl=False)
    assert not any("uefi" in c for c in bios) and "vga" in bios


def test_vm_gl_uses_desktop_gpu(tmp_path):
    """Con dos gráficas, SPICE GL va en la de arranque (la del escritorio): con la otra,
    virt-manager enseña la VM en negro."""
    from pathlib import Path
    from isobuilder.core import vm
    for name, boot in (("renderD128", "1"), ("renderD129", "0")):
        (tmp_path / name / "device").mkdir(parents=True)
        (tmp_path / name / "device" / "boot_vga").write_text(boot + "\n")
    assert vm.display_render_node(tmp_path) == "/dev/dri/renderD128"
    cmd = vm.virt_install_command("x", Path("/h/x.iso"), Path("/h/t.qcow2"), bios=False, gl=True,
                                  rendernode="/dev/dri/renderD128")
    assert "spice,gl.enable=yes,gl.rendernode=/dev/dri/renderD128,listen=none" in cmd
    assert vm.display_render_node(tmp_path / "nada") is None


def test_vm_stable_uuid_and_start_resolution():
    """La VM se redefine en cada prueba con la misma UUID (virt-manager guarda por UUID el
    «ajustar la VM a la ventana») y arranca a 1920×1080, no a los 1280×800 de QEMU."""
    from pathlib import Path
    from isobuilder.core import vm
    cmd = vm.virt_install_command("isobuilder-x", Path("/h/x.iso"), Path("/h/t.qcow2"), bios=False, gl=True)
    assert cmd[cmd.index("--uuid") + 1] == vm.domain_uuid("isobuilder-x") == vm.domain_uuid("isobuilder-x")
    assert vm.domain_uuid("isobuilder-x") != vm.domain_uuid("isobuilder-y")
    assert "./devices/video/model/resolution/@x=1920" in cmd


def test_packagelist_ignores_makepkg_warnings():
    # El aviso de PACKAGER salía mezclado con la lista y nada contaba como «ya compilado».
    out = ("==> ADVERTENCIA: PACKAGER debería tener el formato «Nombre de ejemplo <email>»\n"
           "/w/aur/brave-bin/pkgs/brave-bin-1:1.0-1-x86_64.pkg.tar.zst\n")
    assert localrepo._packagelist(out) == [Path("/w/aur/brave-bin/pkgs/brave-bin-1:1.0-1-x86_64.pkg.tar.zst")]
    assert re.fullmatch(r"[^<>]+ <[^<>@]+@[^<>]+>", localrepo.PACKAGER)


def test_own_pkgbuild_reused_until_recipe_changes(tmp_path):
    src = tmp_path / "pkgbuilds" / "miapp"
    src.mkdir(parents=True)
    (src / "PKGBUILD").write_text(MINI_PKGBUILD.format(name="miapp", desc="App"))
    runner = Runner()

    def build():
        work = localrepo.prepare_own_pkg(tmp_path / "work", src)
        return localrepo.build_own_pkgbuild(runner, work, src)

    first = build()
    assert len(first) == 1 and first[0].is_file()
    mtime = first[0].stat().st_mtime_ns
    assert build() == first and first[0].stat().st_mtime_ns == mtime     # igual: se reutiliza
    # Lo que deja makepkg en la carpeta original al compilar a mano no cuenta como cambio.
    (src / "src").mkdir()
    (src / "src" / "x").write_text("x")
    (src / "fuente-descargada.whl").write_bytes(b"0" * (localrepo.RECIPE_FILE_MAX + 1))
    assert build()[0].stat().st_mtime_ns == mtime
    (src / "PKGBUILD").write_text((src / "PKGBUILD").read_text() + "# cambio\n")
    again = build()
    assert again == first and again[0].stat().st_mtime_ns != mtime        # receta nueva: se compila


def test_root_steps_say_why(monkeypatch):
    events = []
    r = Runner(events.append, dry_run=True, interactive=False)
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    r.run_root(["true"], reason="Para crear la ISO.")
    assert [(e.kind, e.text) for e in events][0] == ("auth", "Para crear la ISO.")


def test_srcinfo_depends_and_libraries_needed(tmp_path):
    def recipe(name, depends):
        d = tmp_path / name
        d.mkdir()
        (d / "PKGBUILD").write_text(MINI_PKGBUILD.format(name=name, desc=name)
                                    + f"depends=({' '.join(depends)})\n")
        return d
    app = recipe("forja", ["python", "'python-sdk>=0.2'"])
    sdk = recipe("python-sdk", ["python-base"])
    base = recipe("python-base", [])
    other = recipe("python-otra", [])
    assert localrepo.srcinfo(app)[0].depends == ["python", "python-sdk"]
    libs = {d: localrepo.srcinfo(d) for d in (sdk, base, other)}
    # La que necesita Forja y, a su vez, la que necesita esa; la que no usa nadie, no.
    assert localrepo.libraries_needed([localrepo.srcinfo(app)], libs) == [sdk, base]
    assert localrepo.is_library_recipe(sdk) and not localrepo.is_library_recipe(app)
    assert localrepo.recipe_summary(app) == ("Forja", "forja")


def test_catalog_flatpak_roundtrip_and_flathub_check():
    import io
    import tomllib
    import urllib.error
    from isoinstall.backend.catalog import load_catalog, parse_catalog
    from isobuilder.core.tomlwrite import catalog_to_toml
    from isoinstall.backend.catalog import BUILTIN_FILE
    cat = load_catalog(BUILTIN_FILE)
    back = parse_catalog(tomllib.loads(catalog_to_toml(cat)))
    item = back.item("chrome-flatpak")
    assert item.flatpak == ["com.google.Chrome"] and item.packages == []
    assert back.item("firefox-flatpak").group == "firefox" == back.item("firefox").group

    class Resp(io.BytesIO):
        status = 200
    def opener(url, timeout):
        if url.endswith("org.gimp.GIMP"):
            return Resp(b"{}")
        raise urllib.error.HTTPError(url, 404, "no", {}, None)
    assert localrepo.on_flathub("org.gimp.GIMP", opener) and not localrepo.on_flathub("org.no.Hay", opener)
    assert localrepo.FLATPAK_ID.match("com.brave.Browser") and not localrepo.FLATPAK_ID.match("gimp")


def test_own_program_not_checked_by_default(project, releng, tmp_path):
    from isoinstall.backend.catalog import load_catalog
    programs = [localrepo.OwnPackage("miapp", "App"), localrepo.OwnPackage("otra", "Otra", default=False),
                localrepo.OwnPackage("miapp-ia", "Extra", main=False)]
    repo = tmp_path / "repo"
    repo.mkdir()
    prof = generate_profile(project, repo, releng=releng, catalog_src=project.catalog_path(),
                            own_programs=programs)
    cat = load_catalog(prof / "airootfs/etc/isoinstall/catalog.toml")
    assert cat.item("miapp").default and not cat.item("otra").default and not cat.item("miapp-ia").default


def test_remote_repo_goes_to_installer(project, releng, tmp_path):
    import shutil as sh
    from isobuilder.core.tomlwrite import save_project
    key = Path.home() / "github/zebus3d-packages/zebus3d.gpg"
    if not key.is_file() or not sh.which("gpg"):
        pytest.skip("sin la clave del repo o sin gpg")
    sh.copy(key, project.root / "repo.gpg")
    project.own_remote_name, project.own_remote_key = "zebus3d", "repo.gpg"
    project.own_remote_url = "https://github.com/zebus3d/zebus3d-packages/releases/download/x86_64"
    save_project(project)
    project = load_project(project.path)
    assert project.own_remote_name == "zebus3d" and project.own_remote_key == "repo.gpg"
    prof = generate_profile(project, tmp_path / "norepo", releng=releng,
                            catalog_src=project.catalog_path(), plasma_profile=False)
    data = json.loads((prof / "airootfs/etc/isoinstall/project.json").read_text())
    remote = data["remote_repo"]
    assert remote["url"] == project.own_remote_url and re.fullmatch(r"[0-9A-F]{40}", remote["fingerprint"])
    assert "BEGIN PGP PUBLIC KEY BLOCK" in remote["key"]


def test_remote_repo_needs_all_three(project):
    project.own_remote_url = "https://example.org/repo"
    assert any("los tres o ninguno" in e for e in project.validate())
    project.own_remote_name, project.own_remote_key = "zebus3d", "no-existe.gpg"
    assert any("No existe la clave" in e for e in project.validate())


def test_makepkg_lists_packages_after_pkgver(tmp_path):
    """Con pkgver() (recetas de git), la versión cambia al compilar: el paquete que vale es el de
    la lista de después, no el de antes (si no, no entraba en el repo y no se avisaba)."""
    old = tmp_path / "pkgs/app-r1.aaa-1-any.pkg.tar.zst"
    new = tmp_path / "pkgs/app-r2.bbb-1-any.pkg.tar.zst"

    class FakeRunner(Runner):
        listed = 0

        def run(self, argv, cwd=None, env=None, check=True, capture=False):
            if argv[:2] == ["makepkg", "--packagelist"]:
                self.listed += 1
                return f"{old if self.listed == 1 else new}\n"
            new.parent.mkdir(parents=True, exist_ok=True)
            new.write_text("")
            return ""

    assert localrepo._makepkg(FakeRunner(lambda e: None), tmp_path, reuse=False) == [new]
