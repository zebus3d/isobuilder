"""De InstallConfig + Hardware al plan completo de instalación (lista de pasos).

No ejecuta nada: es una función pura, así que se prueba comparando los comandos generados.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from .actions import TARGET, Cmd, Step, WriteFile, chroot
from .catalog import Catalog
from .config import InstallConfig
from .desktop import DesktopProfile
from .disk import Layout, PlanError, build_disk_step
from .drivers import NVIDIA_AUR_PACKAGES, TOUCHPAD_XORG, DriverPlan, choose_drivers
from .hardware import Hardware
from .mirrors import mirror_args  # noqa: F401 - antes vivía aquí; las pruebas lo importan de aquí

# Ayudante de AUR: solo se instala si el sistema lleva algo de AUR (Brave, NVIDIA antiguos…),
# para poder actualizarlo. Viaja precompilado en el repo local de la ISO.
AUR_HELPER = "yay-bin"

BASE_PACKAGES = [
    "base", "base-devel", "linux-firmware", "networkmanager", "sudo", "vim",
    "man-db", "man-pages", "bash-completion", "git", "reflector", "pacman-contrib",
    "dosfstools", "e2fsprogs", "ntfs-3g", "exfatprogs", "zram-generator", "terminus-font",
]
SHELL_PACKAGES = {"bash": [], "zsh": ["zsh", "zsh-completions"], "fish": ["fish"]}
SHELL_PATH = {"bash": "/bin/bash", "zsh": "/usr/bin/zsh", "fish": "/usr/bin/fish"}
VM_PACKAGES = {"kvm": ["qemu-guest-agent", "spice-vdagent"], "qemu": ["qemu-guest-agent", "spice-vdagent"],
               "oracle": ["virtualbox-guest-utils"], "vmware": ["open-vm-tools"]}
VM_SERVICES = {"kvm": ["qemu-guest-agent"], "qemu": ["qemu-guest-agent"],
               "oracle": ["vboxservice"], "vmware": ["vmtoolsd"]}
ENABLE_MULTILIB = r"/^#\[multilib\]/,/^#Include/ s/^#//"


@dataclass
class Plan:
    steps: list[Step]
    layout: Layout
    packages: list[str] = field(default_factory=list)
    services: list[str] = field(default_factory=list)
    drivers: DriverPlan = field(default_factory=DriverPlan)

    def destructive_commands(self) -> list[str]:
        return [a.display() for s in self.steps for a in s.actions
                if isinstance(a, Cmd) and a.destructive]


def build_plan(cfg: InstallConfig, hw: Hardware, profiles: dict[str, DesktopProfile],
               catalog: Catalog, post_scripts: list[str] | None = None) -> Plan:
    if cfg.base == "void":
        from .plan_void import build_void_plan
        return build_void_plan(cfg, hw, profiles, catalog, post_scripts)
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
    drivers = (choose_drivers(hw.pci, hw.cpu_vendor, hw.laptop, multilib, cfg.nvidia_driver, cfg.kernel)
               if cfg.gpu_drivers else DriverPlan(packages=["linux-firmware"]))
    packages = _packages(cfg, hw, lay, desktop, sw_pkgs, drivers)
    aur = set(catalog.aur_packages()) | set(NVIDIA_AUR_PACKAGES)
    if any(p in aur for p in packages) and AUR_HELPER not in packages:
        packages.append(AUR_HELPER)
    services = _services(cfg, hw, lay, desktop, sw_services, drivers)

    system = _system_step(cfg, sw_repos, drivers, hw.laptop, catalog.mime_defaults(selected), packages)
    if desktop.look_and_feel:
        # Como EndeavourOS: startplasma ve el paquete y deja sus valores en ~/.config/kdedefaults.
        system.add(WriteFile("/etc/xdg/kdeglobals", f"[KDE]\nLookAndFeelPackage={desktop.look_and_feel}\n"))
    steps = [
        _prepare_step(cfg, sw_repos),
        disk_step,
        # vconsole.conf antes de pacstrap: el initramfs que genera pacstrap ya lleva el teclado
        # y la letra de la consola, y no hay que rehacerlo después (ver _system_step).
        # fetch baja antes los paquetes a la caché del disco nuevo desde varios mirrors a la vez
        # (pacman tira de uno solo); pacstrap ya los encuentra y solo baja lo que falte.
        Step("pacstrap", "Instalar los paquetes").add(
            WriteFile("/etc/vconsole.conf", _vconsole(cfg)),
            Cmd("python3", "-m", "isoinstall.backend.mirrors", "fetch", *packages, check=False),
            Cmd("pacstrap", "-K", TARGET, *packages)),
        _fstab_step(lay),
        _locale_step(cfg),
        _users_step(cfg),
        system,
        _bootloader_step(cfg, hw, lay, drivers.kernel_params),
    ]
    if cfg.disk.snapshots:
        steps.append(_snapshots_step())
    steps.append(Step("services", "Activar servicios").add(*(chroot("systemctl", "enable", s)
                                                            for s in services)))
    if "flatpak" in packages:
        steps.append(_flatpak_step(flatpaks))
    if post_scripts:
        steps.append(_post_step(post_scripts))
    # Los paquetes descargados (~2 GB) no le sirven a nadie en el disco instalado.
    steps.append(Step("finish", "Terminar").add(Cmd("find", f"{TARGET}/var/cache/pacman/pkg", "-mindepth", "1",
                                                    "-delete", check=False),
                                                Cmd("sync"),
                                                *(Cmd("swapoff", s, check=False) for s in lay.swap),
                                                Cmd("umount", "-R", TARGET, check=False)))
    return Plan(steps=[s for s in steps if s.actions], layout=lay, packages=packages,
                services=services, drivers=drivers)


# --- piezas ------------------------------------------------------------------------------------


def _packages(cfg: InstallConfig, hw: Hardware, lay: Layout, desktop: DesktopProfile,
              software: list[str], drivers: DriverPlan) -> list[str]:
    pkgs = list(BASE_PACKAGES)
    pkgs.append(cfg.kernel)
    if hw.cpu_vendor in ("intel", "amd"):
        pkgs.append(f"{hw.cpu_vendor}-ucode")
    pkgs += SHELL_PACKAGES[cfg.shell]
    fs = {lay.root_fs} | {p.filesystem for p in cfg.disk.partitions}
    if "btrfs" in fs:
        pkgs.append("btrfs-progs")
    if "xfs" in fs:
        pkgs.append("xfsprogs")
    if cfg.bootloader == "grub":
        pkgs.append("grub")
        if hw.uefi:
            pkgs.append("efibootmgr")
        if lay.keeps_other_os:
            pkgs.append("os-prober")
    else:
        pkgs.append("efibootmgr")
    if cfg.disk.snapshots:
        pkgs += ["snapper", "snap-pac", "grub-btrfs", "inotify-tools"]
    pkgs += drivers.packages
    pkgs += VM_PACKAGES.get(hw.virtual_machine, [])
    pkgs += desktop.packages + software + cfg.extra_packages
    # Los headers del kernel (~70 MB, decenas de miles de ficheros) solo hacen falta para
    # compilar módulos DKMS (NVIDIA antiguas, Broadcom wl, VirtualBox…).
    if any(p.endswith("-dkms") for p in pkgs):
        pkgs.insert(pkgs.index(cfg.kernel) + 1, f"{cfg.kernel}-headers")
    return list(dict.fromkeys(p for p in pkgs if p))


def _services(cfg: InstallConfig, hw: Hardware, lay: Layout, desktop: DesktopProfile,
              software: list[str], drivers: DriverPlan) -> list[str]:
    svcs = ["NetworkManager", "systemd-timesyncd", "fstrim.timer", "reflector.timer"]
    if desktop.display_manager:
        svcs.append(desktop.display_manager)
    svcs += desktop.services + software + cfg.services
    svcs += VM_SERVICES.get(hw.virtual_machine, [])
    svcs += drivers.services
    if cfg.disk.snapshots:
        svcs += ["snapper-timeline.timer", "snapper-cleanup.timer", "grub-btrfsd"]
    return list(dict.fromkeys(svcs))


def reflector_conf(country: str) -> str:
    """Para reflector.timer del sistema instalado: la misma elección cada semana."""
    lines = ["# Lo usa reflector.timer (cada semana): los mirrors más rápidos.",
             "--save /etc/pacman.d/mirrorlist", "--protocol https", "--age 12", "--latest 25",
             "--fastest 10", "--sort rate", "--threads 8"]
    if country:
        lines.insert(2, f'--country "{country}"')
    return "\n".join(lines) + "\n"


def _prepare_step(cfg: InstallConfig, repos: list[str]) -> Step:
    """En el sistema live: hora, mirrors, llavero y repos extra antes de descargar nada."""
    step = Step("prepare", "Preparar la instalación")
    step.add(Cmd("timedatectl", "set-ntp", "true", check=False))
    # Con Internet ya, se miden los mirrors en ese momento (si el país tiene pocos, también los del
    # mundo) y la velocidad, que decide las descargas en paralelo; pacstrap copia la lista al
    # sistema. Si falla, se queda la de la ISO (la ordena reflector.service al arrancar).
    # --reuse: si el instalador ya los midió en segundo plano (mientras se rellenaban las
    # pantallas) para ese país, no se repite; si sigue midiendo, se espera a que acabe.
    step.add(Cmd("python3", "-m", "isoinstall.backend.mirrors", "live", "--reuse",
                 *([cfg.mirror_country] if cfg.mirror_country else []), check=False))
    if "multilib" in repos:
        step.add(Cmd("sed", "-i", ENABLE_MULTILIB, "/etc/pacman.conf"))
    step.add(Cmd("pacman", "-Sy", "--noconfirm", "--needed", "archlinux-keyring", check=False))
    return step


def _fstab_step(lay: Layout) -> Step:
    return Step("fstab", "Generar fstab").add(Cmd("genfstab", "-U", TARGET, stdout_to="/etc/fstab"))


def _locale_step(cfg: InstallConfig) -> Step:
    locales = list(dict.fromkeys([cfg.locale, "en_US.UTF-8"]))
    step = Step("locale", "Idioma, teclado y hora")
    step.add(WriteFile("/etc/locale.gen", "".join(f"{loc} UTF-8\n" for loc in locales), append=True),
             chroot("locale-gen"),
             WriteFile("/etc/locale.conf", f"LANG={cfg.locale}\n"),
             WriteFile("/etc/X11/xorg.conf.d/00-keyboard.conf",
                       'Section "InputClass"\n    Identifier "system-keyboard"\n'
                       '    MatchIsKeyboard "on"\n'
                       f'    Option "XkbLayout" "{cfg.xkb_layout}"\nEndSection\n'),
             chroot("ln", "-sf", f"/usr/share/zoneinfo/{cfg.timezone}", "/etc/localtime"),
             chroot("hwclock", "--systohc", check=False),
             WriteFile("/etc/hostname", f"{cfg.hostname}\n"),
             WriteFile("/etc/hosts", "127.0.0.1 localhost\n::1 localhost\n"
                                     f"127.0.1.1 {cfg.hostname}.localdomain {cfg.hostname}\n"))
    return step


def _vconsole(cfg: InstallConfig) -> str:
    return f"KEYMAP={cfg.keymap}\nFONT=ter-v22n\n"


# Con una /home que se conserva, la cuenta nueva tiene que llevar el mismo número de usuario (UID)
# que el dueño de su carpeta, o no podría escribir en sus archivos. Si no tiene carpeta, se le da
# un número que no sea el dueño de la carpeta de otra persona. $1 es el usuario; el resto, opciones.
USERADD_KEEP_HOME = """\
name=$1; shift
owners=$(stat -c %u /home/*/ 2>/dev/null)
if [ -d "/home/$name" ]; then
    uid=$(stat -c %u "/home/$name")
else
    uid=1000
    while printf '%s\\n' "$owners" | grep -qx "$uid" || getent passwd "$uid" >/dev/null; do
        uid=$((uid + 1))
    done
fi
if [ "$uid" -ge 1000 ] && [ "$uid" -lt 60000 ] && ! getent passwd "$uid" >/dev/null; then
    set -- -u "$uid" "$@"
fi
exec useradd -m "$@" "$name"
"""


def _users_step(cfg: InstallConfig, ch=chroot) -> Step:
    u = cfg.user
    step = Step("users", "Usuarios")
    groups = "wheel" if u.sudo else "users"
    options = ("-G", groups, "-s", SHELL_PATH[cfg.shell], *(("-c", u.full_name) if u.full_name else ()))
    if cfg.disk.keeps_home():
        step.add(ch("sh", "-c", USERADD_KEEP_HOME, "useradd", u.username, *options))
    else:
        step.add(ch("useradd", "-m", *options, u.username))
    step.add(_set_password(u.username, u.password, u.password_hash, ch))
    if cfg.shell == "zsh":
        # Sin ~/.zshrc, zsh abre su asistente de configuración en la primera terminal. La config
        # común está en /etc/zsh/zshrc; touch respeta un .zshrc que ya viniera de /etc/skel.
        zshrc = f"/home/{u.username}/.zshrc"
        step.add(ch("touch", zshrc), ch("chown", f"{u.username}:", zshrc))
    if u.sudo:
        step.add(WriteFile("/etc/sudoers.d/10-wheel", "%wheel ALL=(ALL:ALL) ALL\n", mode=0o440))
    if cfg.lock_root:
        step.add(ch("passwd", "-l", "root"))
    else:
        step.add(_set_password("root", cfg.root_password, cfg.root_password_hash, ch))
    return step


def _set_password(user: str, password: str, password_hash: str, ch=chroot) -> Cmd:
    if password_hash:
        return ch("chpasswd", "-e", stdin=f"{user}:{password_hash}\n", secret_stdin=True)
    return ch("chpasswd", stdin=f"{user}:{password}\n", secret_stdin=True)


# Starship pinta el prompt de todas las terminales del sistema (bash, zsh y fish).
# Lanzadores que se cuelan en el menú como dependencias del escritorio y que nadie ha elegido:
# las herramientas de desarrollo de Qt (qt6-tools, que necesitan kwin y plasma-workspace), las
# de prueba de cámaras V4L2 (v4l-utils, por ffmpeg), las de Vulkan (por el Centro de
# información), lstopo (hwloc), las de avahi y la web de CUPS (las impresoras ya se configuran en
# Preferencias del sistema). No se pueden desinstalar sin romper lo que las necesita, así que
# solo se ocultan: un .desktop con el mismo nombre en /usr/local/share/applications tiene
# prioridad sobre el del paquete y no lo pisa ninguna actualización. Para volver a ver uno,
# basta con borrar su fichero de esa carpeta.
HIDDEN_LAUNCHERS = {
    "designer": "Qt Widgets Designer", "linguist": "Qt Linguist", "assistant": "Qt Assistant",
    "qdbusviewer": "Qt D-Bus Viewer", "qv4l2": "Qt V4L2 test Utility",
    "qvidcap": "Qt V4L2 video capture utility", "vkcube": "Vulkan Cube", "vkcubepp": "Vulkan Cube",
    "lstopo": "Hardware Locality lstopo", "bssh": "Avahi SSH Server Browser",
    "bvnc": "Avahi VNC Server Browser", "avahi-discover": "Avahi Zeroconf Browser",
    "cups": "Manage Printing",
}


# Flathub. Siempre que se instale Flatpak (por una app de Flathub o porque se marcó «Flatpak») se
# añade Flathub, el repositorio oficial: sin él, Flatpak y Discover no tienen de dónde instalar.
# Las apps elegidas se instalan durante la instalación (es un netinstall: hay red). Si algo falla,
# el mismo script lo reintenta en cada arranque hasta conseguirlo y deja una marca. Con las
# apps va el tema Breeze de GTK, para que las de GTK (y los diálogos de Chromium) se vean como
# Plasma; los diálogos de abrir y guardar ya son los de KDE por xdg-desktop-portal-kde.
FLATHUB = "https://dl.flathub.org/repo/flathub.flatpakrepo"
FLATPAK_THEME = "org.gtk.Gtk3theme.Breeze"
FLATPAK_SCRIPT = "/usr/local/lib/isoinstall/flatpak-apps.sh"
FLATPAK_DONE = "/var/lib/isoinstall/flatpak-apps.done"
FLATPAK_UNIT = "isoinstall-flatpak-apps.service"


def flatpak_script(refs: list[str]) -> str:
    lines = ["#!/bin/sh",
             "# Añade Flathub e instala las apps elegidas al instalar el sistema.",
             "set -e",
             f"flatpak remote-add --if-not-exists flathub {FLATHUB}"]
    if refs:
        lines.append("flatpak install -y --noninteractive --or-update flathub "
                     + " ".join([*refs, FLATPAK_THEME]))
    lines += [f"mkdir -p {Path(FLATPAK_DONE).parent}", f"touch {FLATPAK_DONE}"]
    return "\n".join(lines) + "\n"


FLATPAK_SERVICE = f"""[Unit]
Description=Añadir Flathub e instalar las apps elegidas al instalar el sistema
Wants=network-online.target
After=network-online.target
ConditionPathExists=!{FLATPAK_DONE}

[Service]
Type=oneshot
ExecStart={FLATPAK_SCRIPT}

[Install]
WantedBy=multi-user.target
"""


def _flatpak_step(refs: list[str]) -> Step:
    return Step("flatpak", "Flathub y sus apps").add(
        WriteFile(FLATPAK_SCRIPT, flatpak_script(refs), mode=0o755),
        WriteFile(f"/etc/systemd/system/{FLATPAK_UNIT}", FLATPAK_SERVICE),
        chroot("systemctl", "enable", FLATPAK_UNIT),
        # Si falla (sin red en este momento, Flathub caído…), lo reintenta el servicio al arrancar.
        chroot(FLATPAK_SCRIPT, check=False))


def hidden_launcher(name: str) -> str:
    return f"[Desktop Entry]\nType=Application\nName={name}\nNoDisplay=true\n"


# El prompt de serie es /etc/starship.toml (el de la distro): Starship solo lee el del usuario, así
# que se le indica con STARSHIP_CONFIG mientras el usuario no tenga su ~/.config/starship.toml.
STARSHIP_SYSTEM = "/etc/starship.toml"
STARSHIP_INIT = {
    "/etc/bash.bashrc": '\n# Prompt con Starship: el de la distro, o el tuyo si creas ~/.config/starship.toml\n'
                        '[ -f "$HOME/.config/starship.toml" ] || export STARSHIP_CONFIG=/etc/starship.toml\n'
                        '[[ $- == *i* ]] && command -v starship >/dev/null && eval "$(starship init bash)"\n',
    "/etc/zsh/zshrc": '\n# Prompt con Starship: el de la distro, o el tuyo si creas ~/.config/starship.toml\n'
                      '[ -f "$HOME/.config/starship.toml" ] || export STARSHIP_CONFIG=/etc/starship.toml\n'
                      '[[ -o interactive ]] && (( $+commands[starship] )) && eval "$(starship init zsh)"\n',
    "/etc/fish/conf.d/starship.fish": '# Prompt con Starship: el de la distro, o el tuyo si creas ~/.config/starship.toml\n'
                                      'test -f ~/.config/starship.toml; or set -gx STARSHIP_CONFIG /etc/starship.toml\n'
                                      'status is-interactive; and type -q starship; and starship init fish | source\n',
}
# El de la ISO (si el autor de la distro puso el suyo en el proyecto) y, si no, el del instalador.
STARSHIP_FILES = [Path("/etc/isoinstall/starship.toml"),
                  Path(__file__).resolve().parent.parent / "starship.toml"]


def starship_config() -> str:
    return next((f.read_text() for f in STARSHIP_FILES if f.is_file()), "")


# fastfetch lee /etc/xdg/fastfetch/config.jsonc si el usuario no tiene la suya. Igual que con
# Starship: la de la distro (fastfetch.jsonc junto a distro.toml) o la del instalador.
FASTFETCH_SYSTEM = "/etc/xdg/fastfetch/config.jsonc"
FASTFETCH_FILES = [Path("/etc/isoinstall/fastfetch.jsonc"),
                   Path(__file__).resolve().parent.parent / "fastfetch.jsonc"]


def fastfetch_config() -> str:
    return next((f.read_text() for f in FASTFETCH_FILES if f.is_file()), "")


def remote_repo_actions(repo: dict) -> list:
    """El repo por internet de los programas propios en el sistema instalado: su clave en el
    llavero de pacman (firmada en local, como hace EndeavourOS con la suya) y su sección en
    pacman.conf. Lo que vino del repo local de la ISO se actualiza desde aquí con pacman -Syu."""
    if not repo.get("url"):
        return []
    name, key_file = repo["name"], f"/etc/pacman.d/{repo['name']}.gpg"
    return [WriteFile(key_file, repo["key"]),
            chroot("pacman-key", "--add", key_file),
            chroot("pacman-key", "--lsign-key", repo["fingerprint"]),
            WriteFile("/etc/pacman.conf", f"\n[{name}]\nSigLevel = Required DatabaseRequired\n"
                                          f"Server = {repo['url']}\n", append=True)]


def _system_step(cfg: InstallConfig, repos: list[str], drivers: DriverPlan, laptop: bool,
                 mime: dict[str, str], packages: list[str] | None = None) -> Step:
    step = Step("system", "Ajustes del sistema")
    step.add(WriteFile("/etc/xdg/reflector/reflector.conf", reflector_conf(cfg.mirror_country)))
    if cfg.disk.swap == "zram":
        # Como Fedora: zram del tamaño de la RAM (máx. 8 GiB), zstd y prioridad alta. Y los
        # ajustes de la ArchWiki para swap en zram: es RAM comprimida (rápida), así que conviene
        # usarla pronto (swappiness alta) y sin leer páginas por adelantado (page-cluster 0).
        step.add(WriteFile("/etc/systemd/zram-generator.conf",
                           "[zram0]\nzram-size = min(ram, 8192)\ncompression-algorithm = zstd\n"
                           "swap-priority = 100\n"),
                 WriteFile("/etc/sysctl.d/99-vm-zram-parameters.conf",
                           "vm.swappiness = 180\nvm.watermark_boost_factor = 0\n"
                           "vm.watermark_scale_factor = 125\nvm.page-cluster = 0\n"))
    else:
        step.add(WriteFile("/etc/systemd/zram-generator.conf", ""))
    # Color, ILoveCandy y las descargas en paralelo que se midieron en el live.
    step.add(Cmd("python3", "-m", "isoinstall.backend.mirrors", "target", check=False))
    if "multilib" in repos:
        step.add(chroot("sed", "-i", ENABLE_MULTILIB, "/etc/pacman.conf"))
    step.add(*remote_repo_actions(cfg.remote_repo))
    if drivers.remove_kms_hook:
        # Lo único que cambia el initramfs tras pacstrap (que ya lo generó al instalar el
        # kernel): solo entonces se rehace.
        step.add(chroot("sed", "-i", "/^HOOKS=/ s/ kms//", "/etc/mkinitcpio.conf"),
                 chroot("mkinitcpio", "-P"))
    _desktop_files(step, cfg, laptop, mime, packages)
    return step


def _desktop_files(step: Step, cfg: InstallConfig, laptop: bool, mime: dict[str, str],
                   packages: list[str] | None, bashrc: str = "/etc/bash.bashrc") -> None:
    """Lo del escritorio que no depende de la base: touchpad, lanzadores ocultos, aplicaciones
    por defecto, el prompt de Starship y la configuración de fastfetch. bashrc: dónde se activa
    Starship en bash (Void no lee /etc/bash.bashrc, sino /etc/bash/bashrc.d/*.sh)."""
    if laptop:
        step.add(WriteFile("/etc/X11/xorg.conf.d/30-touchpad.conf", TOUCHPAD_XORG))
    if cfg.desktop != "none":
        for desktop_id, name in HIDDEN_LAUNCHERS.items():
            step.add(WriteFile(f"/usr/local/share/applications/{desktop_id}.desktop",
                               hidden_launcher(name)))
    if mime:
        step.add(WriteFile("/etc/xdg/mimeapps.list", "[Default Applications]\n"
                           + "".join(f"{k}={v}\n" for k, v in mime.items())))
    if "starship" in (packages or []):
        shells = {"/etc/bash.bashrc": (True, bashrc), "/etc/zsh/zshrc": ("zsh" in packages, None),
                  "/etc/fish/conf.d/starship.fish": ("fish" in packages, None)}
        for key, (wanted, path) in shells.items():
            path = path or key
            if wanted:
                step.add(WriteFile(path, STARSHIP_INIT[key], append=path.endswith("rc")))
        config = starship_config()
        if config:
            step.add(WriteFile(STARSHIP_SYSTEM, config))
    if "fastfetch" in (packages or []):
        config = fastfetch_config()
        if config:
            step.add(WriteFile(FASTFETCH_SYSTEM, config))


def _bootloader_step(cfg: InstallConfig, hw: Hardware, lay: Layout, kernel_params: list[str],
                     ch=chroot) -> Step:
    step = Step("bootloader", "Gestor de arranque")
    extra = " ".join(kernel_params)
    if cfg.bootloader == "systemd-boot":
        options = f"root=PARTUUID={lay.root_partuuid} rw"
        if lay.btrfs_subvol:
            options += f" rootflags=subvol={lay.btrfs_subvol}"
        if extra:
            options += " " + extra
        entry = (f"title   {cfg.distro_name}\nlinux   /vmlinuz-{cfg.kernel}\n"
                 f"initrd  /initramfs-{cfg.kernel}.img\noptions {options}\n")
        step.add(ch("bootctl", f"--esp-path={lay.esp_mount}", "install"),
                 WriteFile(f"{lay.esp_mount}/loader/loader.conf",
                           f"default {cfg.distro_id}.conf\ntimeout 3\nconsole-mode max\neditor no\n"),
                 WriteFile(f"{lay.esp_mount}/loader/entries/{cfg.distro_id}.conf", entry),
                 WriteFile(f"{lay.esp_mount}/loader/entries/{cfg.distro_id}-fallback.conf",
                           entry.replace(f"initramfs-{cfg.kernel}.img",
                                         f"initramfs-{cfg.kernel}-fallback.img")
                                .replace(cfg.distro_name, f"{cfg.distro_name} (fallback)", 1)))
        return step

    sed = [f's/^GRUB_DISTRIBUTOR=.*/GRUB_DISTRIBUTOR="{_sed_escape(cfg.distro_name)}"/']
    if extra:
        sed.append(f's/^GRUB_CMDLINE_LINUX_DEFAULT="\\(.*\\)"/GRUB_CMDLINE_LINUX_DEFAULT="\\1 {extra}"/')
    if lay.keeps_other_os:
        sed.append("s/^#\\?GRUB_DISABLE_OS_PROBER=.*/GRUB_DISABLE_OS_PROBER=false/")
    step.add(ch("sed", "-i", "; ".join(sed), "/etc/default/grub"))
    if hw.uefi:
        step.add(ch("grub-install", "--target=x86_64-efi", f"--efi-directory={lay.esp_mount}",
                        f"--bootloader-id={cfg.distro_id}"))
        if not lay.keeps_other_os:
            # Copia en EFI/BOOT/BOOTX64.EFI: arranca aunque la placa olvide la entrada de NVRAM.
            step.add(ch("grub-install", "--target=x86_64-efi", f"--efi-directory={lay.esp_mount}",
                            "--removable", check=False))
        elif lay.fallback_if_missing:
            # La misma copia, pero sin pisar la que haya puesto otro sistema (Windows, otro Linux).
            step.add(ch("sh", "-c", f"[ -e {lay.esp_mount}/EFI/BOOT/BOOTX64.EFI ] || grub-install "
                                    f"--target=x86_64-efi --efi-directory={lay.esp_mount} --removable",
                        check=False))
    else:
        step.add(ch("grub-install", "--target=i386-pc", lay.boot_disk))
    step.add(ch("grub-mkconfig", "-o", "/boot/grub/grub.cfg"))
    return step


def _snapshots_step() -> Step:
    """snapper sobre @snapshots ya montado en /.snapshots (sin `snapper create-config`, que
    crearía su propio subvolumen y chocaría con el nuestro)."""
    cfg_path = "/etc/snapper/configs/root"
    return Step("snapshots", "Snapshots (snapper)").add(
        chroot("cp", "/usr/share/snapper/config-templates/default", cfg_path),
        chroot("sed", "-i",
               's|^SUBVOLUME=.*|SUBVOLUME="/"|; s|^ALLOW_GROUPS=.*|ALLOW_GROUPS="wheel"|; '
               's|^TIMELINE_LIMIT_HOURLY=.*|TIMELINE_LIMIT_HOURLY="5"|; '
               's|^TIMELINE_LIMIT_DAILY=.*|TIMELINE_LIMIT_DAILY="7"|; '
               's|^TIMELINE_LIMIT_WEEKLY=.*|TIMELINE_LIMIT_WEEKLY="0"|; '
               's|^TIMELINE_LIMIT_MONTHLY=.*|TIMELINE_LIMIT_MONTHLY="0"|; '
               's|^TIMELINE_LIMIT_YEARLY=.*|TIMELINE_LIMIT_YEARLY="0"|',
               cfg_path),
        WriteFile("/etc/conf.d/snapper", 'SNAPPER_CONFIGS="root"\n'),
        chroot("chmod", "750", "/.snapshots"),
        chroot("chown", ":wheel", "/.snapshots"),
    )


def _post_step(scripts: list[str], ch=chroot) -> Step:
    step = Step("post", "Scripts de la distro")
    for i, script in enumerate(scripts):
        name = f"/root/isoinstall-post-{i:02d}-{Path(script).name}"
        step.add(Cmd("install", "-m", "700", script, TARGET + name),
                 ch("bash", name),
                 Cmd("rm", "-f", TARGET + name))
    return step


def _sed_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("/", "\\/").replace("&", "\\&").replace('"', '\\"')
