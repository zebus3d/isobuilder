"""El proyecto de una distro: un fichero TOML con todo lo que define la ISO.

Las rutas relativas del proyecto (catálogo, scripts, config de Plasma capturada) se resuelven
respecto a la carpeta del fichero TOML.
"""

from __future__ import annotations

import getpass
import re
import time
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

ID_RE = re.compile(r"^[a-z][a-z0-9-]{1,30}$")
BASES = ("arch", "void")    # de qué distro sale la ISO (ver isoinstall/backend/distro.py)
PKG_RE = re.compile(r"^[a-z0-9@._+-]+$")

# Programas privados del autor: solo los ve (y solo van en sus ISOs) quien construye con su
# usuario. Para el resto, el builder no los muestra ni los mete en la ISO aunque el distro.toml
# los nombre, así que el instalador tampoco los ofrece. Incluye la librería que solo usa Forja.
PRIVATE_RECIPES = frozenset({"forja", "wpsradar", "python-claude-agent-sdk"})
PRIVATE_OWNERS = frozenset({"zebus", "zebus3d"})


def private_allowed() -> bool:
    try:
        return getpass.getuser() in PRIVATE_OWNERS
    except (KeyError, OSError):
        return False


def is_private_recipe(path: Path) -> bool:
    return path.name in PRIVATE_RECIPES and not private_allowed()


def is_void_only(path: Path) -> bool:
    """Una receta de arch/ que solo está para las ISOs de Void (void/<receta>/void.toml con
    «void_only = true»): en Arch ese programa ya está en los repos (y en el catálogo), y la
    receta solo sirve para bajar sus fuentes y compilarlo dentro de Void."""
    if path.parent.name != "arch":
        return False
    conf = path.parent.parent / "void" / path.name / "void.toml"
    try:
        return tomllib.loads(conf.read_text()).get("void_only") is True
    except (OSError, tomllib.TOMLDecodeError):
        return False


class ProjectError(ValueError):
    pass


def make_id(name: str) -> str:
    """«Mi Distro Española» → «mi-distro-espanola»: identificador válido a partir del nombre visible."""
    import unicodedata
    plain = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    out = re.sub(r"[^a-z0-9]+", "-", plain).strip("-")[:31].strip("-")
    if not out or not out[0].isalpha():
        out = ("d" + out)[:31]
    return out if ID_RE.match(out) else "midistro"


# Los de KWin (BorderSize).
BORDER_SIZES = ("None", "NoSides", "Tiny", "Normal", "Large", "VeryLarge", "Huge", "VeryHuge", "Oversized")


@dataclass
class Project:
    path: Path                              # el .toml
    base: str = "arch"                      # "arch" (archiso) o "void" (void-mklive, glibc)
    name: str = "Mi Distro"
    id: str = "midistro"
    version: str = ""                       # vacío = fecha de hoy (AAAA.MM.DD)
    publisher: str = ""
    label: str = ""                         # etiqueta del volumen ISO (máx. 32)

    live_packages: list[str] = field(default_factory=list)
    live_keymap: str = "es"
    live_xkb_layout: str = "es"
    # Además del instalador a pantalla completa (la entrada de siempre), una entrada de arranque
    # «live con escritorio»: Plasma con el instalador en una ventana, para montar el disco y
    # renombrar carpetas (p. ej. la home vieja, y reinstalar con el mismo usuario) antes de instalar.
    live_desktop: bool = True

    installer_defaults: dict = field(default_factory=dict)
    installer_theme: dict = field(default_factory=dict)

    aur_packages: list[str] = field(default_factory=list)
    nvidia_legacy: bool = True              # compilar las ramas 580xx/470xx para GPUs antiguas

    plasma_capture: bool = False
    plasma_profile_name: str = ""

    # El tema de la distro, a partir de Brisa oscuro (ver theme.py). Vacío = lo de Brisa.
    theme_colors: str = ""                  # un esquema de colores (.colors)
    theme_icons: str = ""                   # carpeta de un tema de iconos
    theme_cursors: str = ""                 # carpeta de un tema de punteros
    theme_decoration: str = ""              # carpeta de una decoración de ventanas Aurorae
    theme_borders: str = ""                 # bordes de ventana: None, Tiny, Normal…

    catalog_file: str = ""                  # relativo al proyecto; vacío = el de ejemplo
    post_install_scripts: list[str] = field(default_factory=list)
    own_pkgbuilds: list[str] = field(default_factory=list)   # recetas propias elegidas para la ISO
    own_folder: str = ""                    # carpeta con todas tus recetas (p. ej. ~/github/zebus3d-packages)
    own_not_default: list[str] = field(default_factory=list)  # van en la ISO pero salen desmarcadas
    # Repo de pacman por internet con tus programas (p. ej. la release de ~/github/zebus3d-packages): el
    # sistema instalado lo usa para actualizarlos con pacman -Syu. Vacío = solo los de la ISO.
    own_remote_name: str = ""               # nombre del repo en pacman.conf (el de su .db)
    own_remote_url: str = ""                # https://… donde están el .db y los paquetes
    own_remote_key: str = ""                # clave pública (.gpg) con la que están firmados
    services_live: list[str] = field(default_factory=list)

    # --- rutas derivadas -----------------------------------------------------------------------

    @property
    def is_void(self) -> bool:
        return self.base == "void"

    def ignored_for_base(self) -> list[str]:
        """Lo del proyecto que esta base no usa (en Void: AUR y el repo de pacman)."""
        if not self.is_void:
            return []
        out = []
        if self.aur_packages:
            out.append("[aur] packages (AUR solo existe en Arch)")
        if self.own_remote_url:
            out.append("[own] remote_* (repo de pacman)")
        return out

    @property
    def root(self) -> Path:
        return self.path.parent

    @property
    def work_dir(self) -> Path:
        return self.root / "work"

    @property
    def out_dir(self) -> Path:
        return self.root / "out"

    @property
    def plasma_dir(self) -> Path:
        return self.root / "plasma"

    @property
    def has_theme(self) -> bool:
        return any((self.theme_colors, self.theme_icons, self.theme_cursors, self.theme_decoration,
                    self.theme_borders))

    def theme_path(self, key: str) -> Path | None:
        """`key`: colors, icons, cursors o decoration."""
        value = getattr(self, f"theme_{key}")
        return (self.root / Path(value).expanduser()).resolve() if value else None

    def _theme_errors(self) -> list[str]:
        errors = []
        colors, cursors, deco = (self.theme_path(k) for k in ("colors", "cursors", "decoration"))
        if colors and not (colors.is_file() and colors.suffix == ".colors"):
            errors.append(f"theme.colors: no es un esquema de colores (.colors): {colors}")
        icons = self.theme_path("icons")
        if icons and not (icons / "index.theme").is_file():
            errors.append(f"theme.icons: no es un tema de iconos (falta index.theme): {icons}")
        if cursors and not (cursors / "cursors").is_dir():
            errors.append(f"theme.cursors: no es un tema de punteros (falta cursors/): {cursors}")
        if deco and not (deco / f"{deco.name}rc").is_file():
            errors.append(f"theme.decoration: no es una decoración Aurorae (falta {deco.name}rc): {deco}")
        if self.theme_borders and self.theme_borders not in BORDER_SIZES:
            errors.append(f"theme.borders: «{self.theme_borders}» no vale; usa {', '.join(BORDER_SIZES)}.")
        return errors

    @property
    def iso_version(self) -> str:
        return self.version or time.strftime("%Y.%m.%d")

    @property
    def iso_label(self) -> str:
        return (self.label or f"{self.id.upper().replace('-', '_')}_{time.strftime('%Y%m')}")[:32]

    def catalog_path(self) -> Path | None:
        return (self.root / self.catalog_file) if self.catalog_file else None

    def own_pkgbuild_dirs(self) -> list[Path]:
        dirs = [(self.root / Path(d).expanduser()).resolve() for d in self.own_pkgbuilds]
        return [d for d in dirs if not is_private_recipe(d) and (self.is_void or not is_void_only(d))]

    def own_not_default_dirs(self) -> list[Path]:
        return [(self.root / Path(d).expanduser()).resolve() for d in self.own_not_default]

    def own_folder_path(self) -> Path | None:
        return (self.root / Path(self.own_folder).expanduser()).resolve() if self.own_folder else None

    def own_folder_recipes(self) -> list[Path]:
        """Todas las recetas de la carpeta de recetas, elegidas o no (cada subcarpeta con PKGBUILD).
        Si la carpeta tiene arch/ (y void/ al lado, para las ISOs de Void), están en arch/."""
        folder = self.own_folder_path()
        if not folder or not folder.is_dir():
            return []
        if (folder / "arch").is_dir():
            folder = folder / "arch"
        return sorted(d for d in folder.iterdir()
                      if (d / "PKGBUILD").is_file() and not is_private_recipe(d)
                      and (self.is_void or not is_void_only(d)))

    def own_remote_key_path(self) -> Path | None:
        return (self.root / Path(self.own_remote_key).expanduser()).resolve() if self.own_remote_key else None

    def script_paths(self) -> list[Path]:
        return [self.root / s for s in self.post_install_scripts]

    def validate(self) -> list[str]:
        errors = []
        if self.base not in BASES:
            errors.append(f"distro.base: «{self.base}» no vale; usa {' o '.join(BASES)}.")
        if not ID_RE.match(self.id):
            errors.append("distro.id: minúsculas, números y guiones; empieza por letra (2-31).")
        if not self.name.strip():
            errors.append("distro.name está vacío.")
        bad = [p for p in self.live_packages + self.aur_packages if not PKG_RE.match(p)]
        if bad:
            errors.append(f"Nombres de paquete no válidos: {', '.join(bad)}")
        errors += self._theme_errors()
        cat = self.catalog_path()
        if cat and not cat.is_file():
            errors.append(f"No existe el catálogo {cat}")
        for d in self.own_pkgbuild_dirs():
            if not (d / "PKGBUILD").is_file():
                errors.append(f"No hay PKGBUILD en {d}")
        folder = self.own_folder_path()
        if folder and not folder.is_dir():
            errors.append(f"No existe la carpeta de tus recetas {folder}")
        remote = [self.own_remote_name, self.own_remote_url, self.own_remote_key]
        if any(remote) and not all(remote):
            errors.append("own: remote_name, remote_url y remote_key van juntos (los tres o ninguno).")
        if self.own_remote_name and not PKG_RE.match(self.own_remote_name):
            errors.append(f"own.remote_name no es un nombre de repo válido: {self.own_remote_name}")
        if self.own_remote_url and not self.own_remote_url.startswith("https://"):
            errors.append("own.remote_url tiene que empezar por https://")
        key = self.own_remote_key_path()
        if key and not key.is_file():
            errors.append(f"No existe la clave del repo {key}")
        for s in self.script_paths():
            if not s.is_file():
                errors.append(f"No existe el script {s}")
        return errors


def load_project(path: str | Path) -> Project:
    path = Path(path).expanduser().resolve()
    try:
        with path.open("rb") as fh:
            data = tomllib.load(fh)
    except OSError as exc:
        raise ProjectError(f"No se puede leer {path}: {exc}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise ProjectError(f"{path.name}: TOML no válido: {exc}") from exc

    d, live, inst = data.get("distro", {}), data.get("live", {}), data.get("installer", {})
    aur, plasma, theme = data.get("aur", {}), data.get("plasma", {}), data.get("theme", {})
    p = Project(
        path=path,
        base=str(d.get("base", "arch")),
        name=d.get("name", "Mi Distro"),
        id=d.get("id", "midistro"),
        version=str(d.get("version", "")),
        publisher=d.get("publisher", ""),
        label=d.get("label", ""),
        live_packages=list(live.get("packages", [])),
        live_keymap=live.get("keymap", "es"),
        live_xkb_layout=live.get("xkb_layout", "es"),
        live_desktop=bool(live.get("desktop", True)),
        services_live=list(live.get("services", [])),
        installer_defaults=dict(inst.get("defaults", {})),
        installer_theme=dict(inst.get("theme", {})),
        aur_packages=list(aur.get("packages", [])),
        nvidia_legacy=bool(aur.get("nvidia_legacy", True)),
        plasma_capture=bool(plasma.get("capture", False)),
        plasma_profile_name=plasma.get("profile_name", ""),
        theme_colors=str(theme.get("colors", "")),
        theme_icons=str(theme.get("icons", "")),
        theme_cursors=str(theme.get("cursors", "")),
        theme_decoration=str(theme.get("decoration", "")),
        theme_borders=str(theme.get("borders", "")),
        catalog_file=data.get("catalog", {}).get("file", ""),
        post_install_scripts=list(data.get("post_install", {}).get("scripts", [])),
        own_pkgbuilds=list(data.get("own", {}).get("pkgbuilds", [])),
        own_folder=data.get("own", {}).get("folder", ""),
        own_not_default=list(data.get("own", {}).get("not_default", [])),
        own_remote_name=data.get("own", {}).get("remote_name", ""),
        own_remote_url=data.get("own", {}).get("remote_url", ""),
        own_remote_key=data.get("own", {}).get("remote_key", ""),
    )
    errors = p.validate()
    if errors:
        raise ProjectError("\n".join(errors))
    return p


TEMPLATE = '''# Proyecto de isobuilder. Genera la ISO con:  isobuilder build {file}

[distro]
base = "{base}"               # arch (archiso) o void (void-mklive, glibc)
name = "{name}"
id = "{id}"                 # minúsculas: nombre de la ISO, del repo local y de los paquetes propios
version = ""                # vacío = fecha del día
publisher = ""

[live]
keymap = "es"               # teclado del entorno live (consola)
xkb_layout = "es"           # teclado del instalador (kitty/cage)
packages = []               # paquetes extra solo para la ISO live

[installer.defaults]        # valores iniciales del instalador (el usuario puede cambiarlos)
locale = "es_ES.UTF-8"
keymap = "es"
xkb_layout = "es"
timezone = "Europe/Madrid"
mirror_country = "Spain"
desktop = "{id}-plasma"     # tu Plasma capturado; o plasma, gnome, xfce, hyprland, i3, none
shell = "bash"
kernel = "linux"

[installer.theme]           # colores del instalador (opcional)
primary = "#7aa2f7"
accent = "#7dcfff"

[aur]
packages = []               # extras de AUR (solo si hace falta); yay se añade solo si hay alguno
nvidia_legacy = true        # incluir drivers NVIDIA 580xx y 470xx para gráficas antiguas

[plasma]
capture = false             # true: ofrecer lo capturado con: isobuilder capture-plasma {file}
profile_name = "{name} Plasma"

[theme]                     # aspecto de Plasma para todos: lo que dejes vacío, de Brisa oscuro
colors = ""                 # un esquema de colores, p. ej. ~/.local/share/color-schemes/Mio.colors
icons = ""                  # carpeta de un tema de iconos
cursors = ""                # carpeta de un tema de punteros
decoration = ""             # carpeta de una decoración de ventanas Aurorae
borders = ""                # bordes de ventana: None, Tiny, Normal, Large…

[catalog]
file = "catalog.toml"       # el software que el usuario elige al instalar

[post_install]
scripts = []                # scripts bash que se ejecutan dentro del sistema instalado

[own]
folder = ""                 # carpeta con tus recetas (PKGBUILD), cada una en su subcarpeta
pkgbuilds = []              # las que van en la ISO: se compilan y el instalador las ofrece
not_default = []            # de las anteriores, las que el instalador ofrece sin marcar
remote_name = ""            # opcional: repo de pacman por internet con tus programas, para que
remote_url = ""             #   el sistema instalado los actualice (nombre, https://… y la
remote_key = ""             #   clave pública .gpg que los firma). Los tres o ninguno
'''
