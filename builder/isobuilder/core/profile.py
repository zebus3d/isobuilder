"""Genera el perfil de archiso de la distro a partir de `releng`.

Nunca se toca /usr/share/archiso: se copia a work/profile y se modifica la copia.
"""

from __future__ import annotations

import json
import re
import shutil
import tomllib
from pathlib import Path

from isoinstall.backend.catalog import parse_catalog

from .project import Project

RELENG = Path("/usr/share/archiso/configs/releng")
TEMPLATES = Path(__file__).resolve().parent.parent / "templates"

# Lo que necesita el entorno live para el instalador (además de lo que trae releng).
LIVE_PACKAGES = [
    "isoinstall", "cage", "kitty", "kitty-terminfo", "foot", "foot-terminfo", "python-textual",
    "mesa", "ttf-jetbrains-mono-nerd", "noto-fonts", "noto-fonts-emoji", "terminus-font",
    "xfsprogs", "pciutils", "dosfstools", "e2fsprogs", "ntfs-3g", "exfatprogs",
]
EXEC_FILES = ["/usr/local/bin/isoinstall-launch"]


def generate_profile(project: Project, repo_dir: Path, releng: Path = RELENG,
                     catalog_src: Path | None = None, plasma_profile: bool = False,
                     own_programs: list | None = None) -> Path:
    profile = project.work_dir / "profile"
    if profile.exists():
        shutil.rmtree(profile)
    shutil.copytree(releng, profile, symlinks=True)

    _profiledef(profile / "profiledef.sh", project)
    _boot_menus(profile, project.name)
    _packages(profile / "packages.x86_64", project)
    _pacman_conf(profile, project, repo_dir)

    air = profile / "airootfs"
    _overlay_templates(air, project)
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


def _profiledef(path: Path, p: Project) -> None:
    text = path.read_text()
    text = _sub_var(text, "iso_name", p.id)
    text = _sub_var(text, "iso_label", p.iso_label)
    text = _sub_var(text, "iso_publisher", p.publisher or p.name)
    text = _sub_var(text, "iso_application", f"{p.name} live / instalador")
    text = _sub_var(text, "iso_version", p.iso_version)
    extra = "".join(f'  ["{f}"]="0:0:755"\n' for f in EXEC_FILES)
    text, n = re.subn(r"^file_permissions=\(\n", lambda m: m.group(0) + extra, text, flags=re.M)
    if not n:
        text += "\nfile_permissions+=(\n" + extra + ")\n"
    path.write_text(text)


def _boot_menus(profile: Path, name: str) -> None:
    replacements = [("Arch Linux install medium", f"{name} live / instalador"),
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


def _packages(path: Path, p: Project) -> None:
    current = [ln.strip() for ln in path.read_text().splitlines()]
    wanted = list(dict.fromkeys([ln for ln in current if ln and not ln.startswith("#")]
                                + LIVE_PACKAGES + p.live_packages))
    path.write_text("\n".join(wanted) + "\n")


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


def _overlay_templates(air: Path, p: Project) -> None:
    src = TEMPLATES / "airootfs"
    for f in src.rglob("*"):
        if f.is_file():
            dest = air / f.relative_to(src)
            dest.parent.mkdir(parents=True, exist_ok=True)
            text = f.read_text().replace("@DISTRO_NAME@", p.name).replace("@DISTRO_ID@", p.id) \
                .replace("@XKB_LAYOUT@", p.live_xkb_layout).replace("@KEYMAP@", p.live_keymap)
            dest.write_text(text)
    (air / "etc/vconsole.conf").write_text(f"KEYMAP={p.live_keymap}\nFONT=ter-v22n\n")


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
                  f"default = {'true' if getattr(prog, 'main', True) else 'false'}"]
    # Primero de la lista: es lo propio de la distro y lo que más interesa ver.
    lines = catalog_text.rstrip("\n").splitlines()
    first = next((i for i, l in enumerate(lines) if l.strip() == "[[category]]"), len(lines))
    return "\n".join(lines[:first] + block + [""] + lines[first:]) + "\n"


def _installer_data(air: Path, p: Project, catalog_src: Path | None, plasma_profile: bool,
                    own_programs: list) -> None:
    etc = air / "etc/isoinstall"
    etc.mkdir(parents=True, exist_ok=True)
    defaults = dict(p.installer_defaults)
    if not plasma_profile and defaults.get("desktop") == f"{p.id}-plasma":
        defaults["desktop"] = "plasma"
    project_json = {"distro_name": p.name, "distro_id": p.id, "local_repo": f"/opt/{p.id}/repo",
                    "defaults": defaults, "theme": p.installer_theme}
    (etc / "project.json").write_text(json.dumps(project_json, indent=2, ensure_ascii=False))
    if catalog_src and catalog_src.is_file():
        (etc / "catalog.toml").write_text(own_category(catalog_src.read_text(), own_programs, p.name))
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
