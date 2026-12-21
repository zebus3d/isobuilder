"""El plan de instalación de una ISO de Void: xbps, runit, xchroot y dracut; nada de Arch."""

import pytest

from isoinstall.backend import distro, void_mirrors
from isoinstall.backend.actions import Cmd, WriteFile
from isoinstall.backend.catalog import BUILTIN_FILE, load_catalog, parse_catalog
from isoinstall.backend.config import InstallConfig, UserConfig
from isoinstall.backend.desktop import load_profiles
from isoinstall.backend.disk import PlanError
from isoinstall.backend.drivers import PciDevice, choose_drivers
from isoinstall.backend.hardware import GIB, Disk, Hardware
from isoinstall.backend.plan import build_plan

PROFILES = load_profiles(base="void")
CATALOG = load_catalog(base="void")
ARCH_TOOLS = ("pacman", "pacstrap", "arch-chroot", "systemctl", "genfstab", "mkinitcpio",
              "reflector", "pacman-key", "bootctl")


def hw(pci=None, cpu="amd", uefi=True, vm=""):
    return Hardware(uefi=uefi, cpu_vendor=cpu, gpus=["nvidia"], virtual_machine=vm,
                    pci=pci if pci is not None else [PciDevice("0300", "10de", "2684")],
                    disks=[Disk("/dev/nvme0n1", 500 * GIB, table="gpt",
                                largest_free=(2048, 500 * GIB // 512 - 4096))])


def cfg(**kw):
    c = InstallConfig(base="void", hostname="caja", distro_id="midistro", distro_name="Mi Distro",
                      user=UserConfig(username="ana", password="secreto"), local_repo="/opt/midistro/repo")
    c.disk.device = "/dev/nvme0n1"
    c.disk.snapshots = False
    for k, v in kw.items():
        setattr(c, k, v)
    return c


def plan_of(c=None, h=None, catalog=CATALOG):
    return build_plan(c or cfg(), h or hw(), PROFILES, catalog)


def argvs(plan):
    return [a.argv for s in plan.steps for a in s.actions if isinstance(a, Cmd)]


def step(plan, key):
    return next(s for s in plan.steps if s.key == key)


def test_no_arch_tools_anywhere():
    plan = plan_of()
    used = {a[0] for a in argvs(plan)} | {a[2] for a in argvs(plan) if a[0] == "xchroot" and len(a) > 2}
    assert not used & set(ARCH_TOOLS), used & set(ARCH_TOOLS)
    assert all(a[0] != "arch-chroot" for a in argvs(plan))


def _xbps_confs(plan):
    return {a.path: a.content for s in plan.steps for a in s.actions
            if isinstance(a, WriteFile) and "-repository-" in a.path}


def test_install_with_xbps_from_local_repo_and_mirror():
    plan = plan_of(cfg(mirror_country="Germany"))
    cmd = next(a for a in argvs(plan) if "xbps-install" in a)
    assert cmd[:2] == ("env", "XBPS_ARCH=x86_64")
    assert ("-r", "/mnt") == cmd[cmd.index("-r"):cmd.index("-r") + 2]
    assert ("-C", "/mnt/etc/xbps.d") == cmd[cmd.index("-C"):cmd.index("-C") + 2]
    repos = [cmd[i + 1] for i, a in enumerate(cmd) if a == "-R"]
    assert repos == ["/opt/midistro/repo"]                    # los de internet, en /etc/xbps.d
    confs = _xbps_confs(plan)
    assert set(confs) == {"/etc/xbps.d/00-repository-main.conf", "/etc/xbps.d/10-repository-nonfree.conf"}
    assert "repository=https://repo-fastly.voidlinux.org/current\n" in confs["/etc/xbps.d/00-repository-main.conf"]
    # Antes de instalar: se miden los mirrors (escriben esos ficheros) y se baja en paralelo.
    a = argvs(plan)
    live = a.index(("python3", "-m", "isoinstall.backend.void_mirrors", "live", "--reuse",
                    "--conf", "/mnt/etc/xbps.d", "Germany"))
    pre = next(i for i, x in enumerate(a) if "isoinstall.backend.void_prefetch" in x)
    assert live < pre < a.index(cmd)
    assert ("--country", "Germany") == a[pre][a[pre].index("--country"):a[pre].index("--country") + 2]
    # Las claves del live van antes al disco nuevo (xbps no pregunta)
    keys = next(i for i, x in enumerate(a) if x[:2] == ("cp", "-a"))
    assert keys < pre
    assert "base-system" in plan.packages and "linux" in plan.packages


def test_services_are_runit_links():
    plan = plan_of()
    links = [a for a in argvs(plan) if a[0] == "ln" and a[-1].startswith("/mnt/etc/runit/runsvdir/default/")]
    names = {a[-1].rsplit("/", 1)[1] for a in links}
    assert "elogind" not in names      # se activa por D-Bus (ver plan_void.py)
    for svc in ("dbus", "NetworkManager", "chronyd", "sddm", "bluetoothd", "zramen"):
        assert svc in names
    assert all(a[-2] == f"/etc/sv/{a[-1].rsplit('/', 1)[1]}" for a in links)
    # cups se llama cupsd en Void
    assert "cupsd" in plan.services and "cups" not in plan.services


def test_locale_dracut_and_grub():
    plan = plan_of(cfg(locale="es_PY.UTF-8"))
    flat = [" ".join(a) for a in argvs(plan)]
    assert any("libc-locales" in f and "es_PY" in f for f in flat)
    assert "xchroot /mnt xbps-reconfigure -f glibc-locales" in flat
    # Solo el paquete del kernel (dracut y DKMS), no los 1000 paquetes otra vez.
    assert not any(f.endswith("xbps-reconfigure -fa") for f in flat)
    assert any(f.startswith("xchroot /mnt sh -c k=$(xbps-query -l") for f in flat)
    # /dev, /proc y /sys montados antes de xbps-install (el dracut del kernel los necesita).
    xbps = next(i for i, f in enumerate(flat) if f.startswith("env XBPS_ARCH=x86_64 xbps-install"))
    for d in ("dev", "proc", "sys"):
        i = flat.index(f"mount --rbind /{d} /mnt/{d}")
        assert i < xbps and flat[i + 1] == f"mount --make-rslave /mnt/{d}"
    assert "xgenfstab -U /mnt" in flat
    order = [s.key for s in plan.steps]
    assert order.index("reconfigure") < order.index("bootloader")
    assert any(f.startswith("xchroot /mnt grub-install --target=x86_64-efi") for f in flat)
    assert {"grub", "grub-x86_64-efi", "efibootmgr"} <= set(plan.packages)


def test_bios_grub_without_efi_packages():
    plan = plan_of(h=hw(uefi=False))
    assert "grub-x86_64-efi" not in plan.packages
    assert any(a[:3] == ("xchroot", "/mnt", "grub-install") and "--target=i386-pc" in a
               for a in argvs(plan))


def test_other_kernel_ignores_linux_and_dkms_headers():
    plan = plan_of(cfg(kernel="linux-lts"))
    ignore = [a for a in step(plan, "packages").actions
              if isinstance(a, WriteFile) and a.path.startswith("/etc/xbps.d/")]
    assert ignore and ignore[0].content == "ignorepkg=linux\n"
    # NVIDIA en Void es DKMS: necesita los headers del kernel elegido
    assert "nvidia" in plan.packages and "linux-lts-headers" in plan.packages
    assert "nvidia-suspend" not in plan.services              # unidades de systemd


def test_void_drivers():
    pci = [PciDevice("0300", "8086", "9bc4"), PciDevice("0302", "10de", "1b80"),
           PciDevice("0280", "14e4", "43b1")]
    d = choose_drivers(pci, "intel", laptop=True, multilib=True, base="void")
    for pkg in ("mesa-dri", "mesa-vulkan-intel", "nvidia580", "nvidia580-libs-32bit",
                "broadcom-wl-dkms", "switcheroo-control", "thermald", "mesa-dri-32bit"):
        assert pkg in d.packages, pkg
    assert not any(p.startswith("lib32-") or p.startswith("nvidia-utils") for p in d.packages)
    assert not d.remove_kms_hook
    nouveau = choose_drivers([PciDevice("0300", "10de", "0dc4")], "amd", False, False, base="void")
    assert "mesa-nouveau-dri" in nouveau.packages


def test_steam_turns_on_multilib():
    plan = plan_of(cfg(software=["steam"]))
    assert "/etc/xbps.d/10-repository-multilib-nonfree.conf" in _xbps_confs(plan)
    assert any("--multilib" in x for x in argvs(plan) if "isoinstall.backend.void_mirrors" in x)
    assert {"void-repo-multilib", "void-repo-multilib-nonfree", "nvidia-libs-32bit"} <= set(plan.packages)


def test_validation_grub_only_and_no_snapshots():
    with pytest.raises(PlanError, match="GRUB"):
        plan_of(cfg(bootloader="systemd-boot"))
    c = cfg()
    c.disk.snapshots = True
    with pytest.raises(PlanError, match="snapshots"):
        plan_of(c)


def test_vm_guest_services():
    plan = plan_of(h=hw(pci=[PciDevice("0300", "1af4", "1050")], vm="kvm"))
    assert {"qemu-ga", "spice-vdagent"} <= set(plan.packages)
    assert {"qemu-ga", "spice-vdagentd"} <= set(plan.services)


def test_flatpak_retries_from_rc_local():
    plan = plan_of(cfg(software=["discord"]))          # Discord en Void: desde Flathub
    start = step(plan, "flatpak-start")
    rc = next(a for a in start.actions if isinstance(a, WriteFile) and a.path == "/etc/rc.local")
    assert rc.append and "flatpak-apps.sh" in rc.content
    assert "flatpak" in plan.packages


def test_flatpak_runs_in_the_background():
    """Flathub empieza justo tras instalar los paquetes y se espera al final, antes de desmontar."""
    plan = plan_of(cfg(software=["discord"]))
    order = [s.key for s in plan.steps]
    assert order.index("packages") + 1 == order.index("flatpak-start")
    assert order.index("reconfigure") < order.index("flatpak") < order.index("finish")
    launch = step(plan, "flatpak-start").actions[-1].argv[-1]
    assert launch.startswith("setsid -f ") and launch.endswith("</dev/null >/dev/null 2>&1")
    assert "unshare -m" in launch and "\\$\\$" in launch          # el pid, del sh de dentro
    assert not step(plan, "flatpak").actions[0].check


def test_catalog_for_void():
    full = parse_catalog(__import__("tomllib").loads(BUILTIN_FILE.read_text()))
    void = full.for_base("void")
    ids = {i.id for i in void.items()}
    assert "brave" not in ids                      # de AUR: no existe en Void
    assert void.item("brave-flatpak").default      # el marcado de serie pasa a su variante
    assert void.item("discord").flatpak == ["com.discordapp.Discord"]
    assert void.item("discord").packages == []
    assert void.item("libreoffice").packages == ["libreoffice", "libreoffice-i18n-es"]
    assert not void.aur_packages()
    assert full.for_base("arch") is full


def test_catalog_void_fields_roundtrip():
    from isobuilder.core.tomlwrite import catalog_to_toml
    import tomllib
    full = parse_catalog(tomllib.loads(BUILTIN_FILE.read_text()))
    again = parse_catalog(tomllib.loads(catalog_to_toml(full)))
    assert again.item("printing").void_services == ["cupsd"]
    assert again.item("discord").void_flatpak == ["com.discordapp.Discord"]
    assert again.item("firefox").void_packages == ["firefox"]
    assert again.item("brave").void_packages is None


def test_void_profiles():
    assert set(PROFILES) >= {"plasma", "none"}
    assert PROFILES["plasma"].display_manager == "sddm"
    assert "kde-plasma" in PROFILES["plasma"].packages


def test_mirrors():
    assert void_mirrors.mirror_for("Germany") == "https://repo-de.voidlinux.org"
    assert void_mirrors.mirror_for("Paraguay") == void_mirrors.DEFAULT
    assert void_mirrors.repo_urls("https://m", True)[-1] == "https://m/current/multilib/nonfree"


def test_distro_options():
    assert [v for _, v in distro.bootloaders("void")] == ["grub"]
    assert "linux-zen" not in [v for _, v in distro.kernels("void")]
    assert not distro.has_snapshots("void") and distro.has_snapshots("arch")
    assert distro.normalize("otra") == "arch"


def test_arch_plan_unchanged_by_default():
    c = InstallConfig(user=UserConfig(username="ana", password="x"))
    c.disk.device = "/dev/nvme0n1"
    plan = build_plan(c, hw(), load_profiles(), load_catalog())
    assert any(a[0] == "pacstrap" for a in argvs(plan))


def test_installed_system_details_found_in_vm():
    """Lo que salió al probar el sistema instalado en una VM (2026-12-20)."""
    plan = plan_of(cfg(shell="zsh", xkb_layout="es"))
    files = {a.path: a.content for s in plan.steps for a in s.actions if isinstance(a, WriteFile)}
    # Plasma no lee xorg.conf.d en Wayland, y Void no tiene systemd-localed: kxkbrc de serie.
    assert files["/etc/xdg/kxkbrc"] == "[Layout]\nLayoutList=es\nUse=true\n"
    finish = [a.argv for a in step(plan, "finish").actions]
    # El resolv.conf vacío que deja xchroot se borra antes de desmontar (si no, no hay DNS).
    rm = finish.index(("find", "/mnt/etc/resolv.conf", "-maxdepth", "0", "-type", "f", "-empty", "-delete"))
    assert rm < finish.index(("umount", "-R", "/mnt"))
    # Con zsh, un ~/.zshrc para que no salga el asistente de zsh-newuser-install.
    users = [a.argv for a in step(plan, "users").actions if isinstance(a, Cmd)]
    assert ("xchroot", "/mnt", "touch", "/home/ana/.zshrc") in users
    assert ("xchroot", "/mnt", "chown", "ana:", "/home/ana/.zshrc") in users
    assert not any("zshrc" in " ".join(a) for a in argvs(plan_of(cfg(shell="bash"))))


def test_starship_y_fastfetch_en_void():
    plan = plan_of()
    files = {a.path: a for s in plan.steps for a in s.actions if isinstance(a, WriteFile)}
    assert "starship" in plan.packages and "fastfetch" in plan.packages
    # La bash de Void no lee /etc/bash.bashrc: lee /etc/bash/bashrc, que carga bashrc.d/*.sh
    assert "/etc/bash.bashrc" not in files
    sh = files["/etc/bash/bashrc.d/starship.sh"]
    assert "starship init bash" in sh.content and not sh.append
    # fastfetch sin la tira de colores
    ff = files["/etc/xdg/fastfetch/config.jsonc"].content
    assert '//"colors"' in ff and '"memory"' in ff


def test_base_devel_como_en_arch():
    assert "base-devel" in plan_of().packages
