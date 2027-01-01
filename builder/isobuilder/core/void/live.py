"""El entorno live de una ISO de Void: la carpeta que mklive copia encima del sistema (-I), la
copia de void-mklive con nuestro menú de arranque y los argumentos de mklive.sh.

El live funciona como el de Arch (mismas plantillas de templates/):
  - «Instalar»: tty1 entra solo como root y su ~/.zlogin abre el instalador a pantalla completa
    (cage + kitty, con foot y la consola de respaldo);
  - «live con escritorio» (isoinstall.mode=desktop): tty1 entra como «live» y su ~/.zlogin abre
    Plasma (Wayland) con el instalador en una ventana.
Lo que cambia en Void: el usuario «live» lo crea el initramfs de mklive al arrancar (live.user),
con /etc/skel, así que su ~/.zlogin va en /etc/skel; el autologin de tty1 se hace en
/etc/sv/agetty-tty1/conf (runit), y Plasma se arranca con dbus-run-session (no hay systemd).
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

from isoinstall.backend.catalog import parse_catalog

from ..profile import (DESKTOP_EXEC_FILES, DESKTOP_PARAM, EXEC_FILES, HTTP_MIME, LIVE_USER,
                       _installer_data, _live_mimeapps, _overlay_templates, _zlogin)
from .. import theme
from ..project import Project

# Lo que necesita el live para el instalador (como LIVE_PACKAGES de Arch, con nombres de Void).
LIVE_PACKAGES = [
    "isoinstall", "zsh", "cage", "kitty", "kitty-terminfo", "foot", "foot-terminfo",
    "python3-textual", "mesa-dri", "font-firacode", "nerd-fonts-symbols-ttf", "noto-fonts-ttf",
    "noto-fonts-emoji", "terminus-font", "kbd", "xtools-minimal", "gptfdisk", "parted",
    "btrfs-progs", "xfsprogs", "pciutils", "dosfstools", "e2fsprogs", "ntfs-3g", "exfatprogs",
    "iwd", "dbus", "elogind", "polkit", "curl",
]
# Modo «live con escritorio»: lo justo para Plasma, Dolphin, GParted y Kate.
LIVE_DESKTOP_PACKAGES = [
    "plasma-desktop", "kscreen", "breeze", "breeze-gtk", "polkit-kde-agent", "xdg-desktop-portal-kde",
    "xdg-user-dirs", "dolphin", "kio-admin", "konsole", "kate", "ark", "sudo",
    "kf6-kconfig", "libkf6screen", "procps-ng", "gparted", "xhost", "spice-vdagent",
    # Wi-Fi desde Plasma en el live: el applet de la bandeja y el demonio que lo alimenta.
    "NetworkManager", "plasma-nm",
]
# Servicios de runit del live (además de los que pone mklive: agetty-tty1…6 y udevd). La red, con
# iwd (lo usa el instalador para el Wi-Fi, como en Arch) y dhcpcd. elogind (el «seat» de cage y de
# Plasma) no va aquí: lo arranca por D-Bus agetty-tty1/conf, como hace el servicio sddm de Void.
LIVE_SERVICES = ["dbus", "iwd", "dhcpcd"]
# Con escritorio manda NetworkManager (backend iwd, ver live-desktop/etc/NetworkManager);
# dhcpcd se queda con «down» para no pisarle la IP ni las rutas.
LIVE_DESKTOP_SERVICES = ["NetworkManager"]
FALLBACK_BROWSER = (["firefox"], "firefox.desktop")

AGETTY_TTY1_CONF = f"""# isobuilder: en tty1 se entra solo, y quién depende de la entrada de arranque:
#   «Instalar»                         → root, y su ~/.zlogin abre el instalador;
#   «live con escritorio» ({DESKTOP_PARAM}) → {LIVE_USER}, y su ~/.zlogin abre Plasma.
# Ojo: en Void, agetty-tty2…6 usan este mismo fichero (enlaces), de ahí el «if».
if [ "${{tty}}" = "tty1" ]; then
    # Antes de entrar, elogind tiene que estar en marcha (por D-Bus, como lo arranca el servicio
    # sddm de Void): si no, la sesión se queda sin /run/user/0 y cage no puede abrirse.
    i=0
    while ! sv check dbus >/dev/null 2>&1 && [ $i -lt 150 ]; do sleep 0.1; i=$((i + 1)); done
    dbus-send --system --print-reply --dest=org.freedesktop.DBus /org/freedesktop/DBus \\
        org.freedesktop.DBus.StartServiceByName string:org.freedesktop.login1 uint32:0 >/dev/null 2>&1
    user=root
    grep -qw '{DESKTOP_PARAM}' /proc/cmdline && user={LIVE_USER}
    GETTY_ARGS="--noclear --noreset --autologin $user"
fi
BAUD_RATE=38400
TERM_NAME=linux
"""

ISSUE = """
  @@NAME@@ (live, basado en Void Linux)

  En tty1 se abre el instalador. En las demás consolas (Alt+F2 a F6) puedes entrar como root,
  contraseña «voidlinux». Para abrir el instalador: isoinstall-launch

"""


def live_browser_void(catalog_text: str) -> tuple[list[str], str]:
    """El navegador del escritorio live: el del catálogo (ya con los paquetes de Void) que se
    marca de serie y se instala de los repos; los de Flathub no sirven en el live (no hay red al
    construir). Si no hay ninguno, Firefox."""
    try:
        items = parse_catalog(__import__("tomllib").loads(catalog_text)).items()
    except ValueError:
        items = []
    browsers = [i for i in items if HTTP_MIME in i.mime_defaults and i.packages]
    pick = next((i for i in browsers if i.default), browsers[0] if browsers else None)
    if pick is None:
        return list(FALLBACK_BROWSER[0]), FALLBACK_BROWSER[1]
    return list(pick.packages), pick.mime_defaults[HTTP_MIME]


def prepare_include(project: Project, repo_dir: Path, catalog_src: Path | None,
                    plasma_profile: bool, own_programs: list | None = None,
                    ) -> tuple[Path, list[str], list[str]]:
    """Monta work/void/include y devuelve (carpeta, paquetes extra del live, servicios)."""
    inc = project.work_dir / "void" / "include"
    if inc.exists():
        shutil.rmtree(inc)
    inc.mkdir(parents=True)
    desktop = project.live_desktop

    _installer_data(inc, project, catalog_src, plasma_profile, own_programs or [])
    catalog_text = (inc / "etc/isoinstall/catalog.toml").read_text() \
        if (inc / "etc/isoinstall/catalog.toml").is_file() else ""
    browser_pkgs, browser_desktop = live_browser_void(catalog_text)

    _overlay_templates(inc, project, "airootfs")
    (inc / "etc/vconsole.conf").unlink(missing_ok=True)   # en Void, el teclado va por -k
    if desktop:
        _overlay_templates(inc, project, "live-desktop", {"@BROWSER_DESKTOP@": browser_desktop,
                                                      "@LOOK_AND_FEEL@": theme.theme_id(project)})
        _voidify_desktop(inc)
        _live_mimeapps(inc, {HTTP_MIME: browser_desktop, "x-scheme-handler/https": browser_desktop})
    _zlogin(inc / "root/.zlogin")
    conf = inc / "etc/sv/agetty-tty1/conf"
    conf.parent.mkdir(parents=True, exist_ok=True)
    conf.write_text(AGETTY_TTY1_CONF)
    for f in EXEC_FILES + (DESKTOP_EXEC_FILES if desktop else []):
        target = inc / f.lstrip("/")
        if target.is_file():
            target.chmod(0o755)
    sudoers = inc / "etc/sudoers.d/10-live"
    if sudoers.is_file():
        sudoers.chmod(0o440)
    # El repo local viaja dentro de la ISO para que el instalador lo use (xbps-install -R).
    if repo_dir.is_dir():
        shutil.copytree(repo_dir, inc / "opt" / project.id / "repo")

    packages = list(LIVE_PACKAGES)
    services = list(LIVE_SERVICES)
    if desktop:
        packages += LIVE_DESKTOP_PACKAGES + browser_pkgs
        packages += [f"{project.id}-plasma-config"] if plasma_profile else []
        packages += [theme.package_name(project)] if project.has_theme else []
        services += LIVE_DESKTOP_SERVICES
    packages += project.live_packages
    services += project.services_live
    return inc, list(dict.fromkeys(packages)), list(dict.fromkeys(services))


def _voidify_desktop(inc: Path) -> None:
    """Lo del live con escritorio que en Void es distinto."""
    # Sin systemd: ni su unidad de getty (lo hace agetty-tty1/conf) ni busctl.
    shutil.rmtree(inc / "etc/systemd", ignore_errors=True)
    # En el escritorio la red la lleva NetworkManager; dhcpcd no debe competir por la IP.
    down = inc / "etc/sv/dhcpcd/down"
    down.parent.mkdir(parents=True, exist_ok=True)
    down.write_text("")
    # El usuario lo crea mklive al arrancar con /etc/skel: su ~/.zlogin va ahí.
    home_zlogin = inc / "home" / LIVE_USER / ".zlogin"
    if home_zlogin.is_file():
        skel = inc / "etc/skel/.zlogin"
        skel.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(home_zlogin, skel)
    shutil.rmtree(inc / "home", ignore_errors=True)
    session = inc / "usr/local/bin/isoinstall-session"
    if session.is_file():
        session.write_text(session.read_text().replace(
            "\n    startplasma-wayland ", "\n    dbus-run-session startplasma-wayland "))
    panel = inc / "usr/local/bin/isoinstall-panel"
    if panel.is_file():
        panel.write_text(re.sub(
            r"busctl --user call org\.kde\.plasmashell /PlasmaShell org\.kde\.PlasmaShell evaluateScript \\\n\s*s \"\$script\"",
            'dbus-send --session --print-reply --dest=org.kde.plasmashell /PlasmaShell \\\n'
            '        org.kde.PlasmaShell.evaluateScript "string:$script"', panel.read_text()))


# --- void-mklive: copia con nuestro menú de arranque ------------------------------------------

GRUB_DESKTOP_ENTRY = """    write_entry "${BOOT_TITLE} live con escritorio" "linuxdesktop" "$BOOT_CMDLINE isoinstall.mode=desktop" ""
"""
GRUB_ENTRIES = """    write_entry "Instalar ${BOOT_TITLE}" "linux" "$BOOT_CMDLINE" ""
    write_entry "Instalar ${BOOT_TITLE} (gráficos básicos)" "linuxnogfx" "nomodeset $BOOT_CMDLINE" ""
    write_entry "Instalar ${BOOT_TITLE} (copiando la ISO a la RAM)" "linuxram" "rd.live.ram $BOOT_CMDLINE" ""
"""

ISOLINUX_HEAD = """UI vesamenu.c32
PROMPT 0
TIMEOUT 150
ONTIMEOUT @DEFAULT@

MENU TITLE @@BOOT_TITLE@@
MENU TABMSG Intro para arrancar, Tab para editar la entrada
MENU AUTOBOOT Arranca solo en # segundo{,s}...
MENU BACKGROUND @@SPLASHIMAGE@@
MENU WIDTH 78
MENU MARGIN 1
MENU ROWS 12
MENU VSHIFT 2
MENU TIMEOUTROW 13
MENU TABMSGROW 2
MENU CMDLINEROW 16
MENU HELPMSGROW 20
MENU HELPMSGENDROW 34

MENU COLOR title        * #FF5255FF *
MENU COLOR border       * #00000000 #00000000 none
MENU COLOR sel          * #ffffffff #FF5255FF *
"""
ISOLINUX_APPEND = ("APPEND initrd=/boot/initrd root=live:CDLABEL=VOID_LIVE init=/sbin/init ro rd.luks=0 "
                   "rd.md=0 rd.dm=0 loglevel=4 vconsole.unicode=1 vconsole.keymap=@@KEYMAP@@ "
                   "locale.LANG=@@LOCALE@@ @@BOOT_CMDLINE@@")
ISOLINUX_TAIL = """
LABEL c
MENU LABEL Arrancar el primer disco
COM32 chain.c32
APPEND hd0

LABEL memtest
MENU LABEL Probar la ^memoria (Memtest86+)
LINUX /boot/memtest.bin

LABEL reboot
MENU LABEL Reiniciar
COM32 reboot.c32

LABEL poweroff
MENU LABEL Apagar
COM32 poweroff.c32
"""


def isolinux_cfg(desktop: bool) -> str:
    """El menú BIOS (vesamenu) no pinta bien lo que no es ASCII: sin tildes."""
    entries = []
    if desktop:
        entries.append(("linuxdesktop", "@@BOOT_TITLE@@ live con escritorio", "isoinstall.mode=desktop"))
    entries += [("linux", "Instalar @@BOOT_TITLE@@", ""),
                ("linuxnogfx", "Instalar @@BOOT_TITLE@@ (graficos basicos)", "nomodeset"),
                ("linuxram", "Instalar @@BOOT_TITLE@@ (copiando la ISO a la RAM)", "rd.live.ram")]
    text = ISOLINUX_HEAD.replace("@DEFAULT@", entries[0][0])
    for label, title, extra in entries:
        text += f"\nLABEL {label}\nMENU LABEL {title}\nKERNEL /boot/vmlinuz\n{ISOLINUX_APPEND} {extra}".rstrip() + "\n"
    return text + ISOLINUX_TAIL


class MkliveError(RuntimeError):
    pass


def prepare_mklive(src: Path, dest: Path, desktop: bool, name: str = "") -> Path:
    """Copia void-mklive (el original no se toca) y cambia su menú de arranque: GRUB (UEFI) e
    isolinux (BIOS) con «live con escritorio» (por defecto, si lo hay) e «Instalar»."""
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(src, dest, symlinks=True, ignore=shutil.ignore_patterns(".git"))
    script = dest / "mklive.sh"
    text = script.read_text()
    marker = "\n    write_entries\n"
    if text.count(marker) != 1:
        raise MkliveError("mklive.sh ha cambiado: no se encuentra dónde escribe el menú de GRUB")
    text = text.replace(marker, "\n" + (GRUB_DESKTOP_ENTRY if desktop else "") + GRUB_ENTRIES)
    script.write_text(text)
    pre = dest / "grub/grub_void.cfg.pre"
    pre_text = pre.read_text()
    if desktop:
        pre_text, n = re.subn(r"^default=linux$", "default=linuxdesktop", pre_text, flags=re.M)
        if n != 1:
            raise MkliveError("grub_void.cfg.pre ha cambiado: no se encuentra «default=linux»")
    pre.write_text(pre_text)
    (dest / "isolinux/isolinux.cfg.in").write_text(isolinux_cfg(desktop))
    # El texto de las consolas: el de Void habla de «anon» y de void-installer, que aquí no están.
    (dest / "data/issue").write_text(ISSUE.replace("@@NAME@@", name or "Live"))
    return dest


def mklive_args(project: Project, include: Path, repo_dir: Path, packages: list[str],
                services: list[str], output: Path, cache: Path, fast: bool) -> list[str]:
    """Los argumentos de mklive.sh (los vuelve a validar root_helper.py)."""
    keymap = project.live_keymap or "us"
    locale = project.installer_defaults.get("locale") or "en_US.UTF-8"
    args = ["-a", "x86_64", "-r", str(repo_dir),
            "-r", "https://repo-default.voidlinux.org/current/nonfree",
            "-c", str(cache), "-H", str(cache),
            "-k", keymap, "-l", locale, "-T", project.name,
            "-e", "/bin/zsh",
            "-C", f"live.user={LIVE_USER} live.shell=/bin/zsh",
            "-I", str(include), "-p", " ".join(packages), "-S", " ".join(services),
            "-o", str(output)]
    if fast:
        args += ["-s", "zstd", "-i", "lz4"]
        if "lz4" not in packages:       # dracut comprime el initramfs con el lz4 del live
            args[args.index("-p") + 1] += " lz4"
    return args


def write_mklive_job(work: Path, args: list[str], desktop: bool) -> Path:
    """Lo que root_helper.py lee para lanzar mklive.sh como root."""
    job = work / "void" / "mklive.json"
    job.write_text(json.dumps({"args": args, "desktop": desktop}, indent=2, ensure_ascii=False))
    return job
