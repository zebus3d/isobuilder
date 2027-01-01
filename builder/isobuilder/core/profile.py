"""Genera el perfil de archiso de la distro a partir de `releng`.

Nunca se toca /usr/share/archiso: se copia a work/profile y se modifica la copia.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tomllib
from pathlib import Path

from isoinstall.backend.catalog import load_catalog, parse_catalog
from isoinstall.backend.desktop import builtin_dir

from . import theme
from .project import Project
from .runner import BuildError
from .tomlwrite import catalog_to_toml, value

RELENG = Path("/usr/share/archiso/configs/releng")
TEMPLATES = Path(__file__).resolve().parent.parent / "templates"

# Lo que necesita el entorno live para el instalador (además de lo que trae releng).
LIVE_PACKAGES = [
    "isoinstall", "cage", "kitty", "kitty-terminfo", "foot", "foot-terminfo", "python-textual",
    "mesa", "ttf-fira-code", "ttf-nerd-fonts-symbols-mono", "noto-fonts", "noto-fonts-emoji", "terminus-font",
    "xfsprogs", "pciutils", "dosfstools", "e2fsprogs", "ntfs-3g", "exfatprogs",
]
# Modo «live con escritorio»: lo justo para Plasma, Dolphin con «Abrir como administrador»
# (renombrar /home/<usuario> del disco antes de reinstalar) y GParted para particionar a mano.
LIVE_DESKTOP_PACKAGES = [
    "plasma-desktop", "kscreen", "breeze", "breeze-gtk", "polkit-kde-agent", "xdg-desktop-portal-kde",
    "xdg-user-dirs", "dolphin", "kio-admin", "konsole", "kate", "ark", "sudo",
    # Wi-Fi desde Plasma en el live: el applet de la bandeja y el demonio que lo alimenta.
    "networkmanager", "plasma-nm",
    "gparted", "xorg-xhost",       # gparted se abre como root por pkexec; en Wayland necesita xhost
    # En una VM con SPICE (virt-manager): sin el agente, virt-manager no puede ajustar la
    # resolución del live al tamaño de su ventana. udev lo arranca solo si existe el canal.
    "spice-vdagent",
]
EXEC_FILES = ["/usr/local/bin/isoinstall-launch"]
DESKTOP_EXEC_FILES = ["/usr/local/bin/isoinstall-getty", "/usr/local/bin/isoinstall-session",
                      "/usr/local/bin/isoinstall-window", "/usr/local/bin/isoinstall-panel"]
# Navegador del live si el catálogo no marca ninguno: (paquetes, .desktop)
FALLBACK_BROWSER = (["firefox"], "firefox.desktop")
HTTP_MIME = "x-scheme-handler/http"
DESKTOP_PARAM = "isoinstall.mode=desktop"     # lo lee isoinstall-getty
LIVE_USER, LIVE_UID = "live", 1000


def generate_profile(project: Project, repo_dir: Path, releng: Path = RELENG,
                     catalog_src: Path | None = None, plasma_profile: bool = False,
                     own_programs: list | None = None, fast_compression: bool = False,
                     skip_aur: bool = False) -> Path:
    profile = project.work_dir / "profile"
    if profile.exists():
        shutil.rmtree(profile)
    shutil.copytree(releng, profile, symlinks=True)

    desktop = project.live_desktop
    _profiledef(profile / "profiledef.sh", project, desktop, fast_compression)
    _boot_menus(profile, project.name)
    if desktop:
        _desktop_boot_entries(profile, project.name)
    browser_pkgs, browser_desktop, browser_mimes = live_browser(catalog_src, allow_aur=not skip_aur)
    extra = (LIVE_DESKTOP_PACKAGES + browser_pkgs
             + ([f"{project.id}-plasma-config"] if plasma_profile else [])
             + ([theme.package_name(project)] if project.has_theme else []) if desktop else [])
    _packages(profile / "packages.x86_64", project, extra)
    _pacman_conf(profile, project, repo_dir)

    air = profile / "airootfs"
    _overlay_templates(air, project, "airootfs")
    if desktop:
        _overlay_templates(air, project, "live-desktop", {"@BROWSER_DESKTOP@": browser_desktop,
                                                      "@LOOK_AND_FEEL@": theme.theme_id(project)})
        _live_network(air)
        _live_mimeapps(air, browser_mimes)
        _live_user(air)
        _live_locale(air, project.installer_defaults.get("locale", ""))
    _installer_data(air, project, catalog_src, plasma_profile, own_programs or [])
    _zlogin(air / "root/.zlogin")
    # El repo local viaja dentro de la ISO para que pacstrap lo use al instalar.
    dest = air / "opt" / project.id / "repo"
    if repo_dir.is_dir():
        shutil.copytree(repo_dir, dest)
    return profile


def _sub_var(text: str, var: str, value: str) -> str:
    quoted = value.replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$").replace("`", "\\`")
    new, n = re.subn(rf'^{var}=.*$', lambda _m: f'{var}="{quoted}"', text, flags=re.M)
    return new if n else text + f'\n{var}="{quoted}"\n'


# Compresión del sistema live (medido con mksquashfs en 16 núcleos, sobre /usr/bin, qt6, python y
# locale, 3.6 GB): xz 140 s → 878 MB; zstd-3 4 s → 1150 MB. Sobre paquetes ya comprimidos (el repo
# local, firmware) apenas cambia el tamaño: xz 103 s, zstd-3 2.5 s. xz para publicar, zstd para probar.
FAST_SQUASHFS = "airootfs_image_tool_options=('-comp' 'zstd' '-Xcompression-level' '3' '-b' '1M')"


def _profiledef(path: Path, p: Project, desktop: bool = False, fast: bool = False) -> None:
    text = path.read_text()
    text = _sub_var(text, "iso_name", p.id)
    text = _sub_var(text, "iso_label", p.iso_label)
    text = _sub_var(text, "iso_publisher", p.publisher or p.name)
    text = _sub_var(text, "iso_application", f"{p.name} live / instalador")
    text = _sub_var(text, "iso_version", p.iso_version)
    if fast:
        text, n = re.subn(r"^airootfs_image_tool_options=\(.*?\)$", lambda _m: FAST_SQUASHFS, text,
                          flags=re.M)
        if not n:
            text += "\n" + FAST_SQUASHFS + "\n"
    perms = {f: "0:0:755" for f in EXEC_FILES}
    if desktop:
        perms |= {f: "0:0:755" for f in DESKTOP_EXEC_FILES}
        perms |= {"/etc/gshadow": "0:0:400", "/etc/sudoers.d": "0:0:750",
                  "/etc/sudoers.d/10-live": "0:0:440"}
    extra = "".join(f'  ["{f}"]="{mode}"\n' for f, mode in perms.items())
    text, n = re.subn(r"^file_permissions=\(\n", lambda m: m.group(0) + extra, text, flags=re.M)
    if not n:
        text += "\nfile_permissions+=(\n" + extra + ")\n"
    path.write_text(text)


def _boot_menus(profile: Path, name: str) -> None:
    replacements = [("Boot the Arch Linux install medium", f"Boot the {name} installer"),
                    ("Arch Linux install medium", f"Instalar {name}"),
                    ("Arch Linux live medium", f"{name} live"),
                    ("install Arch Linux", f"install {name}"),
                    ("MENU TITLE Arch Linux", f"MENU TITLE {name}")]
    for sub in ("efiboot", "grub", "syslinux"):
        for f in (profile / sub).rglob("*"):
            if f.is_file() and f.suffix in (".cfg", ".conf"):
                text = f.read_text()
                for old, new in replacements:
                    text = text.replace(old, new)
                f.write_text(text)


def _desktop_boot_entries(profile: Path, name: str) -> None:
    """Copia la entrada principal (ya renombrada por _boot_menus) como «live (escritorio)»,
    con DESKTOP_PARAM, PRIMERA y por defecto en los tres cargadores: systemd-boot (UEFI),
    GRUB y syslinux (BIOS). La de instalar en consola queda justo debajo."""
    install, live = f"Instalar {name}", f"{name} live con escritorio"
    desktop_conf = "00-isobuilder-desktop.conf"
    entry = profile / "efiboot/loader/entries/01-archiso-linux.conf"
    if entry.is_file():
        lines = []
        for ln in entry.read_text().splitlines():
            if ln.startswith("title"):
                ln = ln.replace(install, live)
            elif ln.startswith("sort-key"):
                ln = "sort-key 00"                       # antes que la 01
            elif ln.startswith("options"):
                ln += " " + DESKTOP_PARAM
            lines.append(ln)
        if not any(ln.startswith("sort-key") for ln in lines):
            lines.insert(1, "sort-key 00")
        (entry.parent / desktop_conf).write_text("\n".join(lines) + "\n")
        loader = profile / "efiboot/loader/loader.conf"
        if loader.is_file():
            text = loader.read_text()
            text, n = re.subn(r"^default\s+.*$", f"default {desktop_conf}", text, flags=re.M)
            loader.write_text(text if n else text.rstrip("\n") + f"\ndefault {desktop_conf}\n")

    block_re = re.compile(r'^menuentry "' + re.escape(install) + r' \(.*?--id \'archlinux\' \{\n.*?^\}\n',
                          re.M | re.S)
    for cfg in ("grub/grub.cfg", "grub/loopback.cfg"):
        f = profile / cfg
        if not f.is_file():
            continue
        text = f.read_text()
        m = block_re.search(text)
        if not m:
            continue
        copy = m.group(0).replace(install, live, 1).replace("--id 'archlinux'", "--id 'archlinux-desktop'")
        copy = copy.replace("%KERNEL_PARAMS%", f"{DESKTOP_PARAM} %KERNEL_PARAMS%")
        text = text[:m.start()] + copy + "\n" + text[m.start():]
        f.write_text(re.sub(r"^default=archlinux$", "default=archlinux-desktop", text, flags=re.M))

    f = profile / "syslinux/archiso_sys-linux.cfg"
    if f.is_file():
        text = f.read_text()
        m = re.search(r"^LABEL arch\n.*?(?=\n\n|\Z)", text, re.M | re.S)
        if m:
            copy = m.group(0).replace("LABEL arch\n", "LABEL archdesktop\n", 1).replace(install, live)
            copy = re.sub(r"^(APPEND .*?)%KERNEL_PARAMS%", rf"\1{DESKTOP_PARAM} %KERNEL_PARAMS%",
                          copy, flags=re.M)
            copy = re.sub(r"TEXT HELP\n.*?ENDTEXT", "TEXT HELP\nEscritorio Plasma con el instalador en una "
                          "ventana: monta discos, usa GParted\no renombra carpetas antes de instalar.\nENDTEXT",
                          copy, flags=re.S)
            f.write_text(text[:m.start()] + copy + "\n\n" + text[m.start():])
    f = profile / "syslinux/archiso_sys.cfg"
    if f.is_file():
        f.write_text(re.sub(r"^DEFAULT arch$", "DEFAULT archdesktop", f.read_text(), flags=re.M))


def _packages(path: Path, p: Project, extra: list[str] | None = None) -> None:
    current = [ln.strip() for ln in path.read_text().splitlines()]
    wanted = list(dict.fromkeys([ln for ln in current if ln and not ln.startswith("#")]
                                + LIVE_PACKAGES + (extra or []) + p.live_packages))
    path.write_text("\n".join(wanted) + "\n")


def _live_network(air: Path) -> None:
    """NetworkManager en el live con el mismo iwd que usa el instalador (backend iwd), para que
    el applet de Plasma y iwctl compartan tarjeta. networkd de releng sobra: si sigue mandando
    en las interfaces, NetworkManager no puede gestionarlas. La configuración común de
    NetworkManager va en la plantilla live-desktop."""
    wants = air / "etc/systemd/system/multi-user.target.wants"
    wants.mkdir(parents=True, exist_ok=True)
    for old in ("systemd-networkd.service",):
        (wants / old).unlink(missing_ok=True)
    (air / "etc/systemd/system/sockets.target.wants/systemd-networkd.socket").unlink(missing_ok=True)
    link = wants / "NetworkManager.service"
    if link.exists() or link.is_symlink():
        link.unlink()
    link.symlink_to("/usr/lib/systemd/system/NetworkManager.service")
    # iwd tiene que estar en marcha antes de que NetworkManager pida su backend Wi-Fi.
    dropin = air / "etc/systemd/system/NetworkManager.service.d/10-isobuilder-iwd.conf"
    dropin.parent.mkdir(parents=True, exist_ok=True)
    dropin.write_text("[Unit]\nAfter=iwd.service\nWants=iwd.service\n")


def repo_section(name: str, server: str) -> str:
    return f"\n[{name}]\nSigLevel = Optional TrustAll\nServer = {server}\n"


def _pacman_conf(profile: Path, p: Project, repo_dir: Path) -> None:
    base = (profile / "pacman.conf").read_text()
    # Para construir: el repo local en el disco del builder.
    (profile / "pacman.conf").write_text(base + repo_section(p.id, f"file://{repo_dir}"))
    # Dentro de la ISO: el mismo repo, copiado en /opt/<id>/repo.
    live = profile / "airootfs/etc/pacman.conf"
    live.parent.mkdir(parents=True, exist_ok=True)
    live.write_text(base + repo_section(p.id, f"file:///opt/{p.id}/repo"))


def live_browser(catalog_src: Path | None, allow_aur: bool = True) -> tuple[list[str], str, dict[str, str]]:
    """El navegador del escritorio live: el del catálogo que se marca de serie y abre http
    (en ThunderOS, Brave), por coherencia con lo que se instala; si no hay, Firefox. Con
    --skip-aur no se compila nada de AUR: entonces, el primero que venga de los repos."""
    items = []
    if catalog_src and catalog_src.is_file():
        try:
            items = parse_catalog(tomllib.loads(catalog_src.read_text())).items()
        except (OSError, ValueError):
            items = []
    browsers = [i for i in items if HTTP_MIME in i.mime_defaults and i.packages
                and (allow_aur or not i.aur)]
    pick = next((i for i in browsers if i.default), browsers[0] if browsers else None)
    if pick is None:
        pkgs, desktop = FALLBACK_BROWSER
        return list(pkgs), desktop, {}
    return list(pick.packages), pick.mime_defaults[HTTP_MIME], dict(pick.mime_defaults)


def _live_mimeapps(air: Path, mimes: dict[str, str]) -> None:
    """Los enlaces del live se abren con su navegador."""
    if mimes:
        f = air / "etc/xdg/mimeapps.list"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("[Default Applications]\n" + "".join(f"{k}={v}\n" for k, v in mimes.items()))


def _overlay_templates(air: Path, p: Project, which: str, extra_subs: dict[str, str] | None = None) -> None:
    src = TEMPLATES / which
    for f in src.rglob("*"):
        if f.is_file():
            dest = air / f.relative_to(src)
            dest.parent.mkdir(parents=True, exist_ok=True)
            text = f.read_text().replace("@DISTRO_NAME@", p.name).replace("@DISTRO_ID@", p.id) \
                .replace("@XKB_LAYOUT@", p.live_xkb_layout).replace("@KEYMAP@", p.live_keymap)
            for key, value in (extra_subs or {}).items():
                text = text.replace(key, value)
            dest.write_text(text)
    if which == "airootfs":
        (air / "etc/vconsole.conf").write_text(f"KEYMAP={p.live_keymap}\nFONT=ter-v22n\n")


def _live_user(air: Path) -> None:
    """El usuario «live» sin contraseña (como en el ArchWiki de archiso: passwd, shadow, group y
    gshadow en airootfs; mkarchiso le copia /etc/skel y le da su home). Los grupos del sistema
    que falten los crea systemd-sysusers."""
    etc = air / "etc"
    u, uid = LIVE_USER, LIVE_UID
    lines = {"passwd": f"{u}:x:{uid}:{uid}:Live:/home/{u}:/usr/bin/zsh",
             "shadow": f"{u}::14871::::::",
             "group": f"{u}:x:{uid}:",
             "gshadow": f"{u}:!*::"}
    base = {"passwd": "root:x:0:0:root:/root:/usr/bin/zsh", "shadow": "root::14871::::::",
            "group": "root:x:0:root", "gshadow": "root:!*::root"}
    for name, line in lines.items():
        f = etc / name
        current = f.read_text().rstrip("\n").splitlines() if f.exists() else [base[name]]
        current = [ln for ln in current if not ln.startswith(f"{u}:")]
        f.write_text("\n".join(current + [line]) + "\n")


LOCALE_HOOK = """# remove from airootfs!
[Trigger]
Operation = Install
Operation = Upgrade
Type = Package
Target = glibc

[Action]
Description = Generando el idioma del entorno live...
When = PostTransaction
Depends = glibc
Exec = /usr/bin/locale-gen
"""


def _live_locale(air: Path, locale: str) -> None:
    """El escritorio live en el idioma de la distro. glibc solo trae C.UTF-8: el idioma se
    genera con un hook de pacman durante el pacstrap de mkarchiso (releng los borra después)."""
    if not re.fullmatch(r"[A-Za-z_@.0-9-]+", locale or "") or locale.startswith("C."):
        return
    (air / "etc/locale.gen").write_text(f"{locale} UTF-8\n")
    (air / "etc/locale.conf").write_text(f"LANG={locale}\n")
    hook = air / "etc/pacman.d/hooks/40-isobuilder-locale-gen.hook"
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text(LOCALE_HOOK)


def _own_default(prog) -> bool:
    """Lo que eligió el autor en el builder; si no eligió nada, el principal de cada receta va
    marcado y los extras (myprinter-ia), no."""
    chosen = getattr(prog, "default", None)
    return getattr(prog, "main", True) if chosen is None else chosen


def own_category(catalog_text: str, programs: list, distro_name: str = "") -> str:
    """Pone al principio del catálogo «Programas de <distro>» con los paquetes propios que no
    estén ya en él. Cada uno es opcional en el instalador; el principal de cada receta va marcado
    de serie y los extras de la misma receta (myprinter-ia), desmarcados. Lo que ya aparece en el
    catálogo se respeta tal cual."""
    listed = {pkg for item in parse_catalog(tomllib.loads(catalog_text)).items() for pkg in item.packages}
    new = [p for p in programs if p.name not in listed]
    if not new:
        return catalog_text
    q = json.dumps   # una cadena JSON es una cadena básica válida en TOML
    title = f"Programas de {distro_name}" if distro_name else "Mis programas"
    block = ["[[category]]", 'id = "own"', f"name = {q(title)}"]
    for prog in new:
        block += ["", "[[category.item]]", f"id = {q(prog.name)}",
                  f"name = {q(getattr(prog, 'title', '') or prog.name)}",
                  f"description = {q(prog.description)}", f"packages = [{q(prog.name)}]",
                  f"default = {'true' if _own_default(prog) else 'false'}"]
    # Primero de la lista: es lo propio de la distro y lo que más interesa ver.
    lines = catalog_text.rstrip("\n").splitlines()
    first = next((i for i, l in enumerate(lines) if l.strip() == "[[category]]"), len(lines))
    return "\n".join(lines[:first] + block + [""] + lines[first:]) + "\n"


def key_fingerprint(armored: str) -> str:
    """La huella de la clave pública (para que el instalador la dé por buena con pacman-key)."""
    try:
        out = subprocess.run(["gpg", "--batch", "--with-colons", "--show-keys"], input=armored,
                             capture_output=True, text=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError) as exc:
        raise BuildError(f"No se puede leer la clave del repo con gpg: {exc}") from exc
    fprs = [ln.split(":")[9] for ln in out.splitlines() if ln.startswith("fpr:")]
    if not fprs:
        raise BuildError("La clave del repo (own.remote_key) no es una clave pública de GPG.")
    return fprs[0]


def _installer_data(air: Path, p: Project, catalog_src: Path | None, plasma_profile: bool,
                    own_programs: list) -> None:
    etc = air / "etc/isoinstall"
    etc.mkdir(parents=True, exist_ok=True)
    defaults = dict(p.installer_defaults)
    if not plasma_profile and defaults.get("desktop") == f"{p.id}-plasma":
        defaults["desktop"] = "plasma"
    project_json = {"base": p.base, "distro_name": p.name, "distro_id": p.id,
                    "local_repo": f"/opt/{p.id}/repo",
                    "defaults": defaults, "theme": p.installer_theme}
    if p.own_remote_url and not p.is_void:
        key = p.own_remote_key_path().read_text()
        project_json["remote_repo"] = {"name": p.own_remote_name, "url": p.own_remote_url,
                                       "key": key, "fingerprint": key_fingerprint(key)}
    (etc / "project.json").write_text(json.dumps(project_json, indent=2, ensure_ascii=False))
    if catalog_src and catalog_src.is_file():
        # A la ISO solo va lo que se ofrece: lo apagado en el builder se queda fuera.
        # En Void, con sus paquetes: lo que no existe allí se queda fuera (ver Catalog.for_base).
        offered = catalog_to_toml(load_catalog(catalog_src).offered().for_base(p.base))
        (etc / "catalog.toml").write_text(own_category(offered, own_programs, p.name))
    # El prompt de la distro: starship.toml junto a distro.toml. Sin él, el instalador usa el suyo.
    # Lo mismo con la configuración de fastfetch (fastfetch.jsonc).
    for name in ("starship.toml", "fastfetch.jsonc"):
        if (p.root / name).is_file():
            shutil.copy2(p.root / name, etc / name)
    if p.has_theme:
        # El perfil «plasma» de siempre, con el tema de la distro («Tu Plasma» hereda de él).
        data = tomllib.loads((builtin_dir(p.base) / "plasma.toml").read_text(encoding="utf-8"))
        data["packages"] = data["packages"] + [theme.package_name(p)]
        data["look_and_feel"] = theme.theme_id(p)
        prof = etc / "profiles"
        prof.mkdir(exist_ok=True)
        (prof / "plasma.toml").write_text("".join(f"{k} = {value(v)}\n" for k, v in data.items()),
                                          encoding="utf-8")
    if plasma_profile:
        prof = etc / "profiles"
        prof.mkdir(exist_ok=True)
        name = p.plasma_profile_name or f"{p.name} Plasma"
        (prof / f"{p.id}-plasma.toml").write_text(
            f'extends = "plasma"\nname = "{name}"\n'
            f'description = "Plasma configurado como lo diseñó {p.name}. Recomendado."\n'
            f'order = 5\npackages = ["{p.id}-plasma-config"]\n')
    if p.post_install_scripts:
        post = etc / "post.d"
        post.mkdir(exist_ok=True)
        for i, script in enumerate(p.script_paths()):
            shutil.copy2(script, post / f"{i:02d}-{script.name}")


ZLOGIN_BLOCK = """
# --- isobuilder: abrir el instalador al entrar en tty1 ---
if [[ $(tty) == /dev/tty1 && ! -e /tmp/.isoinstall-launched ]]; then
    touch /tmp/.isoinstall-launched
    /usr/local/bin/isoinstall-launch
    echo
    echo "Para volver a abrir el instalador: isoinstall-launch"
fi
"""


def _zlogin(path: Path) -> None:
    text = path.read_text() if path.exists() else ""
    if "isobuilder:" not in text:
        path.write_text(text.rstrip("\n") + "\n" + ZLOGIN_BLOCK)
