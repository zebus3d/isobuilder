"""El plan de instalación para una ISO de Void (glibc, runit, xbps, dracut).

Es el mismo recorrido que el de Arch (plan.py) y reutiliza lo que no depende de la base (disco,
usuarios, GRUB, ficheros del escritorio, Flathub, scripts), con las piezas de Void, como en el
manual de Void («Installation via chroot»):

  - paquetes: xbps-install -S -r /mnt -C /mnt/etc/xbps.d (con las claves del live copiadas antes,
    los repos en el mirror más rápido medido al instalar y los paquetes ya bajados en paralelo:
    void_mirrors.py y void_prefetch.py);
  - chroot: xchroot (xtools-minimal); fstab: xgenfstab -U;
  - idioma: /etc/default/libc-locales + xbps-reconfigure -f glibc-locales;
  - servicios: enlaces /etc/runit/runsvdir/default/<servicio> → /etc/sv/<servicio>;
  - al final, xbps-reconfigure -fa: dracut rehace el initramfs y GRUB su menú.

Siempre se usa el repo nonfree (microcódigo de Intel, NVIDIA, Broadcom, Vivaldi, Steam…) y, si
algún programa elegido lo pide (Steam), multilib. En el sistema instalado quedan los mismos, vía
los paquetes void-repo-*.
"""

from __future__ import annotations


from . import void_mirrors
from .actions import TARGET, Cmd, Step, WriteFile
from .catalog import Catalog
from .config import InstallConfig
from .desktop import DesktopProfile
from .disk import PlanError, build_disk_step
from .drivers import VOID_DKMS_PACKAGES, DriverPlan, choose_drivers
from .hardware import Hardware

ARCH_TRIPLET = "x86_64"
LIVE_KEYS = "/var/db/xbps/keys"
RUNSVDIR = "/etc/runit/runsvdir/default"

# base-system ya trae runit-void, dhcpcd, wpa_supplicant, el kernel (paquete «linux») y su firmware.
BASE_PACKAGES = [
    "base-system", "void-repo-nonfree", "xtools-minimal", "dracut", "NetworkManager", "dbus",
    "chrony", "sudo", "nano", "vim", "man-pages", "mdocml", "bash-completion", "git", "curl",
    "dosfstools", "e2fsprogs", "ntfs-3g", "exfatprogs", "terminus-font",
]
SHELL_PACKAGES = {"bash": [], "zsh": ["zsh", "zsh-completions"], "fish": ["fish-shell"]}
VM_PACKAGES = {"kvm": ["qemu-ga", "spice-vdagent"], "qemu": ["qemu-ga", "spice-vdagent"],
               "oracle": ["virtualbox-ose-guest"], "vmware": ["open-vm-tools"]}
VM_SERVICES = {"kvm": ["qemu-ga", "spice-vdagentd"], "qemu": ["qemu-ga", "spice-vdagentd"],
               "oracle": ["vboxservice"], "vmware": ["vmtoolsd"]}
MICROCODE = {"intel": "intel-ucode", "amd": "linux-firmware-amd"}
FLATPAK_DONE = "/var/lib/isoinstall/flatpak-apps.done"
FLATPAK_SCRIPT = "/usr/local/lib/isoinstall/flatpak-apps.sh"
RC_LOCAL_RETRY = (
    "\n# isoinstall: si al instalar no se pudieron bajar las apps de Flathub, se reintenta\n"
    f"# en cada arranque hasta conseguirlo (deja {FLATPAK_DONE}).\n"
    f"[ -e {FLATPAK_DONE} ] || ({FLATPAK_SCRIPT} >/var/log/isoinstall-flatpak.log 2>&1 &)\n")


def xchroot(*argv: str, **kw) -> Cmd:
    """Comando dentro del sistema instalado (xchroot monta /dev, /proc, /sys y resolv.conf)."""
    return Cmd("xchroot", TARGET, *argv, **kw)


def build_void_plan(cfg: InstallConfig, hw: Hardware, profiles: dict[str, DesktopProfile],
                    catalog: Catalog, post_scripts: list[str] | None = None):
    from .plan import (Plan, _bootloader_step, _desktop_files, _post_step, _users_step,
                       _vconsole, flatpak_script)
    errors = cfg.validate(hw.uefi)
    if errors:
        raise PlanError("\n".join(errors))
    desktop = profiles.get(cfg.desktop)
    if desktop is None:
        raise PlanError(f"Escritorio desconocido: {cfg.desktop}")

    disk_step, lay = build_disk_step(cfg, hw, label=cfg.distro_id)
    selected = catalog.exclusive(catalog.defaults() if cfg.software is None else cfg.software)
    sw_pkgs, sw_services, sw_repos = catalog.resolve(selected)
    flatpaks = catalog.flatpaks(selected)
    if flatpaks and "flatpak" not in sw_pkgs:
        sw_pkgs.append("flatpak")
    multilib = "multilib" in sw_repos
    drivers = (choose_drivers(hw.pci, hw.cpu_vendor, hw.laptop, multilib, cfg.nvidia_driver,
                              cfg.kernel, base="void")
               if cfg.gpu_drivers else DriverPlan(packages=["linux-firmware"]))
    packages = _packages(cfg, hw, lay, desktop, sw_pkgs, drivers, multilib)
    services = _services(cfg, hw, desktop, sw_services, drivers, packages)
    # Sin medir, Fastly (un CDN): el del país puede estar caído y aún no se ha probado.
    mirror = void_mirrors.DEFAULT

    system = _system_step(cfg, packages, desktop)
    _desktop_files(system, cfg, hw.laptop, catalog.mime_defaults(selected), packages)
    if desktop.look_and_feel:
        system.add(WriteFile("/etc/xdg/kdeglobals", f"[KDE]\nLookAndFeelPackage={desktop.look_and_feel}\n"))

    boot = _bootloader_step(cfg, hw, lay, drivers.kernel_params, ch=xchroot)
    if lay.keeps_other_os:
        # El /etc/default/grub de Void no trae la línea (comentada) que cambia el de Arch.
        boot.actions.insert(1, WriteFile("/etc/default/grub", "GRUB_DISABLE_OS_PROBER=false\n",
                                         append=True))

    steps = [
        disk_step,
        _install_step(cfg, mirror, multilib, packages, _vconsole(cfg)),
        Step("fstab", "Generar fstab").add(Cmd("xgenfstab", "-U", TARGET, stdout_to="/etc/fstab")),
        _locale_step(cfg),
        _users_step(cfg, ch=xchroot),
        system,
        # dracut (initramfs con el teclado, NVIDIA fuera de nouveau…) y el menú de GRUB, con
        # todo ya configurado.
        Step("reconfigure", "Generar el arranque (dracut)").add(xchroot("xbps-reconfigure", "-fa")),
        boot,
        Step("services", "Activar servicios").add(*(_enable(s) for s in services)),
    ]
    if "flatpak" in packages:
        steps.append(Step("flatpak", "Flathub y sus apps").add(
            WriteFile(FLATPAK_SCRIPT, flatpak_script(flatpaks), mode=0o755),
            WriteFile("/etc/rc.local", RC_LOCAL_RETRY, append=True),
            xchroot(FLATPAK_SCRIPT, check=False)))
    if post_scripts:
        steps.append(_post_step(post_scripts, ch=xchroot))
    steps.append(Step("finish", "Terminar").add(Cmd("find", f"{TARGET}/var/cache/xbps", "-mindepth", "1",
                                                    "-delete", check=False),
                                                # xchroot deja un resolv.conf vacío (el punto de
                                                # montaje del de la ISO): con él, openresolv no lo
                                                # rellena al arrancar y no hay DNS. Sin él, lo crea.
                                                Cmd("find", f"{TARGET}/etc/resolv.conf", "-maxdepth", "0",
                                                    "-type", "f", "-empty", "-delete", check=False),
                                                Cmd("sync"),
                                                *(Cmd("swapoff", s, check=False) for s in lay.swap),
                                                Cmd("umount", "-R", TARGET, check=False)))
    return Plan(steps=[s for s in steps if s.actions], layout=lay, packages=packages,
                services=services, drivers=drivers)


# --- piezas ------------------------------------------------------------------------------------


def _packages(cfg: InstallConfig, hw: Hardware, lay, desktop: DesktopProfile, software: list[str],
              drivers: DriverPlan, multilib: bool) -> list[str]:
    pkgs = list(BASE_PACKAGES)
    pkgs.append(cfg.kernel)
    if multilib:
        pkgs += ["void-repo-multilib", "void-repo-multilib-nonfree"]
    if hw.cpu_vendor in MICROCODE:
        pkgs.append(MICROCODE[hw.cpu_vendor])
    pkgs += SHELL_PACKAGES[cfg.shell]
    fs = {lay.root_fs} | {p.filesystem for p in cfg.disk.partitions}
    if "btrfs" in fs:
        pkgs.append("btrfs-progs")
    if "xfs" in fs:
        pkgs.append("xfsprogs")
    pkgs.append("grub")
    if hw.uefi:
        pkgs += ["grub-x86_64-efi", "efibootmgr"]
    if lay.keeps_other_os:
        pkgs.append("os-prober")
    if cfg.disk.swap == "zram":
        pkgs.append("zramen")
    pkgs += drivers.packages
    pkgs += VM_PACKAGES.get(hw.virtual_machine, [])
    pkgs += desktop.packages + software + cfg.extra_packages
    # Lo que compila un módulo con DKMS (NVIDIA, Broadcom wl) necesita los headers del kernel.
    if any(p in VOID_DKMS_PACKAGES or p.endswith("-dkms") for p in pkgs):
        pkgs.insert(pkgs.index(cfg.kernel) + 1, f"{cfg.kernel}-headers")
    return list(dict.fromkeys(p for p in pkgs if p))


def _services(cfg: InstallConfig, hw: Hardware, desktop: DesktopProfile, software: list[str],
              drivers: DriverPlan, packages: list[str]) -> list[str]:
    # elogind NO va como servicio de runit: se activa por D-Bus (el servicio sddm de Void lo arranca
    # así, y sin escritorio, el login por PAM). Con los dos, el de runit llega tarde, monta un tmpfs
    # encima de /run/user y la sesión se queda sin su carpeta (visto en la VM: cage no arranca).
    svcs = ["dbus", "NetworkManager", "chronyd"]
    if cfg.disk.swap == "zram":
        svcs.append("zramen")
    if desktop.display_manager:
        svcs.append(desktop.display_manager)
    svcs += desktop.services + software + cfg.services
    svcs += VM_SERVICES.get(hw.virtual_machine, [])
    svcs += drivers.services
    return list(dict.fromkeys(svcs))


def _enable(service: str) -> Cmd:
    # Desde fuera del chroot, como el instalador de Void: el enlace apunta a la /etc/sv del
    # sistema instalado (es una ruta absoluta que se resuelve al arrancarlo).
    return Cmd("ln", "-sfn", f"/etc/sv/{service}", f"{TARGET}{RUNSVDIR}/{service}")


def _install_step(cfg: InstallConfig, mirror: str, multilib: bool, packages: list[str],
                  vconsole: str) -> Step:
    step = Step("packages", "Instalar los paquetes")
    # Teclado y letra de la consola antes de instalar: dracut los mete en el initramfs.
    step.add(WriteFile("/etc/vconsole.conf", vconsole))
    confdir = f"{TARGET}/etc/xbps.d"
    if cfg.kernel != "linux":
        # base-system depende del kernel «linux»: con otro kernel, xbps no debe instalarlo.
        step.add(WriteFile("/etc/xbps.d/10-isoinstall-kernel.conf", "ignorepkg=linux\n"))
    step.add(Cmd("mkdir", "-p", f"{TARGET}{LIVE_KEYS}", confdir),
             Cmd("cp", "-a", f"{LIVE_KEYS}/.", f"{TARGET}{LIVE_KEYS}/"))
    # Los repos van en el /etc/xbps.d del sistema nuevo (con ellos instala xbps-install y se queda
    # el sistema): primero el mirror del país (o Fastly), por si la medición falla, y luego el más
    # rápido medido aquí y ahora (void_mirrors.py; si ya se midió mientras se rellenaban las
    # pantallas, no se repite).
    for name, text in void_mirrors.repo_confs(mirror, multilib).items():
        step.add(WriteFile(f"/etc/xbps.d/{name}", text))
    country = [cfg.mirror_country] if cfg.mirror_country else []
    step.add(Cmd("python3", "-m", "isoinstall.backend.void_mirrors", "live", "--reuse",
                 "--conf", confdir, *(["--multilib"] if multilib else []), *country, check=False))
    local = ["-R", cfg.local_repo] if cfg.local_repo else []
    # xbps baja de uno en uno: antes, todo a su caché, varios a la vez y entre los mirrors rápidos.
    step.add(Cmd("env", f"XBPS_ARCH={ARCH_TRIPLET}", "python3", "-m", "isoinstall.backend.void_prefetch",
                 "--root", TARGET, "--cache", f"{TARGET}/var/cache/xbps", "-C", confdir, *local,
                 "--measure", *(["--country", cfg.mirror_country] if cfg.mirror_country else []),
                 "--", *packages, check=False))
    step.add(Cmd("env", f"XBPS_ARCH={ARCH_TRIPLET}", "xbps-install", "-S", "-y", "-r", TARGET,
                 "-C", confdir, *local, *packages))
    return step


def _locale_step(cfg: InstallConfig) -> Step:
    locales = list(dict.fromkeys([cfg.locale, "en_US.UTF-8"]))
    step = Step("locale", "Idioma, teclado y hora")
    for loc in locales:
        pattern = loc.replace(".", r"\.")
        step.add(xchroot("sed", "-i", rf"s/^#\({pattern} \)/\1/", "/etc/default/libc-locales"))
    step.add(xchroot("xbps-reconfigure", "-f", "glibc-locales"),
             WriteFile("/etc/locale.conf", f"LANG={cfg.locale}\n"),
             # Void lee el teclado y la letra de la consola de rc.conf (runit).
             WriteFile("/etc/rc.conf", f"\n# isoinstall\nKEYMAP=\"{cfg.keymap}\"\nFONT=\"ter-v22n\"\n"
                                       "HARDWARECLOCK=\"UTC\"\n", append=True),
             # Plasma (KWin en Wayland) no lee xorg.conf.d: en Arch lo saca de systemd-localed,
             # que Void no tiene. Su configuración de serie, para todos los usuarios y SDDM:
             WriteFile("/etc/xdg/kxkbrc", f"[Layout]\nLayoutList={cfg.xkb_layout}\nUse=true\n"),
             WriteFile("/etc/X11/xorg.conf.d/00-keyboard.conf",
                       'Section "InputClass"\n    Identifier "system-keyboard"\n'
                       '    MatchIsKeyboard "on"\n'
                       f'    Option "XkbLayout" "{cfg.xkb_layout}"\nEndSection\n'),
             xchroot("ln", "-sf", f"/usr/share/zoneinfo/{cfg.timezone}", "/etc/localtime"),
             xchroot("hwclock", "--systohc", "--utc", check=False),
             WriteFile("/etc/hostname", f"{cfg.hostname}\n"),
             WriteFile("/etc/hosts", "127.0.0.1 localhost\n::1 localhost\n"
                                     f"127.0.1.1 {cfg.hostname}.localdomain {cfg.hostname}\n"))
    return step


ZRAMEN_CONF = """# isoinstall: como Fedora, zram del tamaño de la RAM (máx. 8 GiB), zstd y prioridad alta.
export ZRAM_COMP_ALGORITHM=zstd
export ZRAM_SIZE=100
export ZRAM_MAX_SIZE=8192
export ZRAM_PRIORITY=100
"""
ZRAM_SYSCTL = ("vm.swappiness = 180\nvm.watermark_boost_factor = 0\n"
               "vm.watermark_scale_factor = 125\nvm.page-cluster = 0\n")


SDDM_WAYLAND = """[General]
DisplayServer=wayland
GreeterEnvironment=QT_WAYLAND_SHELL_INTEGRATION=layer-shell

[Wayland]
CompositorCommand=kwin_wayland --drm --no-lockscreen --no-global-shortcuts --locale1

[Theme]
# El de Plasma (viene con plasma-desktop); sin esto, SDDM usa su tema antiguo «maui».
Current=breeze
"""


def _system_step(cfg: InstallConfig, packages: list[str], desktop: DesktopProfile) -> Step:
    step = Step("system", "Ajustes del sistema")
    # El mirror ya está en /etc/xbps.d (lo dejó el paso de instalar los paquetes).
    if cfg.disk.swap == "zram":
        step.add(WriteFile("/etc/sv/zramen/conf", ZRAMEN_CONF),
                 WriteFile("/etc/sysctl.d/99-vm-zram-parameters.conf", ZRAM_SYSCTL))
    if "pipewire" in packages:
        # El manual de Void (PipeWire): WirePlumber y pipewire-pulse se activan con enlaces en
        # pipewire.conf.d, ALSA con alsa-pipewire, y pipewire se arranca con el autostart de XDG.
        step.add(xchroot("mkdir", "-p", "/etc/pipewire/pipewire.conf.d", "/etc/alsa/conf.d",
                         "/etc/xdg/autostart"),
                 xchroot("ln", "-sf", "/usr/share/examples/wireplumber/10-wireplumber.conf",
                         "/etc/pipewire/pipewire.conf.d/"),
                 xchroot("ln", "-sf", "/usr/share/examples/pipewire/20-pipewire-pulse.conf",
                         "/etc/pipewire/pipewire.conf.d/"),
                 xchroot("ln", "-sf", "/usr/share/applications/pipewire.desktop", "/etc/xdg/autostart/"))
        if "alsa-pipewire" in packages:
            step.add(xchroot("ln", "-sf", "/usr/share/alsa/alsa.conf.d/50-pipewire.conf", "/etc/alsa/conf.d/"),
                     xchroot("ln", "-sf", "/usr/share/alsa/alsa.conf.d/99-pipewire-default.conf",
                             "/etc/alsa/conf.d/"))
    if desktop.display_manager == "sddm":
        # SDDM en Wayland con KWin de compositor (sin Xorg), la configuración que da la ArchWiki
        # para Plasma; plasma-login-manager, el de Arch, no está en Void.
        step.add(WriteFile("/etc/sddm.conf.d/10-wayland.conf", SDDM_WAYLAND))
    return step
