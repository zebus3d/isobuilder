"""Catálogo de software opcional que el usuario elige al instalar.

Lo define el autor de la distro en su proyecto del builder, y la ISO lo lleva en
/etc/isoinstall/catalog.toml. Cada programa tiene `default`: si viene marcado de serie.
El usuario puede marcar o desmarcar cualquiera; el resultado va a InstallConfig.software.

Formato:

    [[category]]
    id = "internet"
    name = "Internet"

    [[category.item]]
    id = "firefox"                 # identificador estable (por defecto, el paquete)
    name = "Firefox"
    description = "Navegador web"
    packages = ["firefox", "firefox-i18n-es-es"]
    default = true
    services = []                  # servicios a habilitar si se elige
    repos = []                     # repos a activar, p. ej. ["multilib"] para Steam
    aur = false                    # true: el builder lo compila de AUR al repo local de la ISO
    mime_defaults = { "x-scheme-handler/http" = "firefox.desktop" }   # app por defecto
    flatpak = []                   # apps de Flathub, p. ej. ["org.mozilla.firefox"]
    group = ""                     # los del mismo grupo se excluyen: marcar uno desmarca el resto
    hidden = false                 # true: se queda en la lista del builder pero no se ofrece

    # Solo para ISOs de Void (en Arch se ignoran). Sin ninguno de los dos, el programa no se
    # ofrece en Void (salvo que sea solo de Flathub, que vale igual en las dos):
    void_packages = ["firefox"]    # sus paquetes en Void
    void_services = []             # sus servicios en Void, si se llaman distinto (cups → cupsd)
    void_flatpak = []              # en Void, desde Flathub (no está en sus repos: Discord…)

Un programa puede venir de los repositorios (packages), de AUR (aur = true) o de Flathub
(flatpak, con packages vacío). Para dar a elegir de dónde se instala, se ponen dos programas con
el mismo group: «Firefox» y «Firefox (Flatpak)».
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path

BUILTIN_FILE = Path(__file__).resolve().parent.parent / "catalog.toml"
ISO_FILE = Path("/etc/isoinstall/catalog.toml")


@dataclass
class CatalogItem:
    id: str
    name: str
    packages: list[str]
    description: str = ""
    default: bool = False
    services: list[str] = field(default_factory=list)
    repos: list[str] = field(default_factory=list)   # p. ej. ["multilib"]
    aur: bool = False               # el builder lo compila desde AUR y lo mete en el repo local
    # Aplicación por defecto si se elige: {"x-scheme-handler/http": "brave-browser.desktop"}
    mime_defaults: dict[str, str] = field(default_factory=dict)
    flatpak: list[str] = field(default_factory=list)   # ids de Flathub (com.brave.Browser)
    group: str = ""                 # variantes del mismo programa: solo se puede elegir una
    # Apagado en el builder: no llega al instalador (ni se compila si es de AUR), pero se
    # conserva en la lista para volver a ofrecerlo.
    hidden: bool = False
    # Void: None = sin decir (el programa no está en Void); ver for_base().
    void_packages: list[str] | None = None
    void_services: list[str] | None = None
    void_flatpak: list[str] = field(default_factory=list)


@dataclass
class Category:
    id: str
    name: str
    items: list[CatalogItem] = field(default_factory=list)


@dataclass
class Catalog:
    categories: list[Category] = field(default_factory=list)

    def items(self) -> list[CatalogItem]:
        return [i for c in self.categories for i in c.items]

    def item(self, item_id: str) -> CatalogItem | None:
        return next((i for i in self.items() if i.id == item_id), None)

    def defaults(self) -> list[str]:
        return [i.id for i in self.items() if i.default and not i.hidden]

    def offered(self) -> "Catalog":
        """Solo lo que se ofrece al instalar (sin lo oculto ni las categorías que se queden vacías)."""
        cats = [Category(c.id, c.name, [i for i in c.items if not i.hidden]) for c in self.categories]
        return Catalog([c for c in cats if c.items])

    def for_base(self, base: str) -> "Catalog":
        """El catálogo con los paquetes de esa base. Arch: tal cual. Void: cada programa con sus
        void_packages (o desde Flathub con void_flatpak); lo que no está en Void se quita. Si se
        quita el marcado de serie de un grupo («Brave», de AUR), pasa a estarlo la primera
        variante que queda («Brave (Flatpak)»)."""
        if base != "void":
            return self
        from dataclasses import replace
        cats: list[Category] = []
        lost_default: set[str] = set()
        for c in self.categories:
            items = []
            for i in c.items:
                if not i.packages and i.flatpak:
                    items.append(replace(i, aur=False))
                elif i.void_packages is not None:
                    items.append(replace(i, packages=list(i.void_packages), aur=False,
                                         services=list(i.void_services if i.void_services is not None
                                                       else i.services)))
                elif i.void_flatpak:
                    items.append(replace(i, packages=[], flatpak=list(i.void_flatpak), aur=False,
                                         services=[]))
                elif i.default and i.group:
                    lost_default.add(i.group)
            cats.append(Category(c.id, c.name, items))
        for c in cats:
            for i in c.items:
                if i.group in lost_default and not i.hidden:
                    i.default = True
                    lost_default.discard(i.group)
        return Catalog([c for c in cats if c.items])

    def mime_defaults(self, selected: list[str]) -> dict[str, str]:
        """Asociaciones por defecto; si dos programas elegidos piden lo mismo, gana el primero."""
        result: dict[str, str] = {}
        for item_id in selected:
            item = self.item(item_id)
            for mime, desktop in (item.mime_defaults.items() if item else ()):
                result.setdefault(mime, desktop)
        return result

    def exclusive(self, selected: list[str]) -> list[str]:
        """Quita las variantes repetidas de un mismo grupo: se queda la primera elegida."""
        seen: set[str] = set()
        result = []
        for item_id in selected:
            item = self.item(item_id)
            if item and item.group:
                if item.group in seen:
                    continue
                seen.add(item.group)
            result.append(item_id)
        return result

    def same_group(self, item_id: str) -> list[str]:
        """Las otras variantes del grupo de item_id (las que hay que desmarcar al marcarlo)."""
        item = self.item(item_id)
        if not item or not item.group:
            return []
        return [i.id for i in self.items() if i.group == item.group and i.id != item_id]

    def flatpaks(self, selected: list[str]) -> list[str]:
        refs: list[str] = []
        for item_id in selected:
            item = self.item(item_id)
            refs += [r for r in (item.flatpak if item else []) if r not in refs]
        return refs

    def aur_packages(self) -> list[str]:
        return [p for i in self.items() if i.aur and not i.hidden for p in i.packages]

    def resolve(self, selected: list[str]) -> tuple[list[str], list[str], list[str]]:
        """Ids elegidos → (paquetes, servicios, repos), sin repetir y en orden estable."""
        pkgs: list[str] = []
        svcs: list[str] = []
        repos: list[str] = []
        for item_id in selected:
            item = self.item(item_id)
            if item is None:
                continue
            pkgs += [p for p in item.packages if p not in pkgs]
            svcs += [s for s in item.services if s not in svcs]
            repos += [r for r in item.repos if r not in repos]
        return pkgs, svcs, repos


def parse_catalog(data: dict) -> Catalog:
    cats: list[Category] = []
    seen: set[str] = set()
    for c in data.get("category", []):
        cat = Category(id=c["id"], name=c.get("name", c["id"]))
        for it in c.get("item", []):
            if it.get("flatpak"):
                pkgs = list(it.get("packages", []))      # de Flathub: puede no tener paquetes
            else:
                pkgs = list(it.get("packages") or [it.get("package") or it["id"]])
            item_id = it.get("id") or pkgs[0]
            if item_id in seen:
                raise ValueError(f"Programa repetido en el catálogo: {item_id!r}")
            seen.add(item_id)
            cat.items.append(CatalogItem(
                id=item_id, name=it.get("name", item_id), packages=pkgs,
                description=it.get("description", ""), default=bool(it.get("default", False)),
                services=list(it.get("services", [])), repos=list(it.get("repos", [])),
                aur=bool(it.get("aur", False)), mime_defaults=dict(it.get("mime_defaults", {})),
                flatpak=list(it.get("flatpak", [])), group=it.get("group", ""),
                hidden=bool(it.get("hidden", False)),
                void_packages=(list(it["void_packages"]) if "void_packages" in it else None),
                void_services=(list(it["void_services"]) if "void_services" in it else None),
                void_flatpak=list(it.get("void_flatpak", []))))
        cats.append(cat)
    return Catalog(cats)


def load_catalog(path: Path | None = None, base: str = "arch") -> Catalog:
    """El de la ISO si existe; si no, el que trae el instalador. El de la ISO ya viene con los
    paquetes de su base (lo escribe el builder); el de serie se traduce aquí (modo prueba)."""
    for candidate in ([path] if path else [ISO_FILE, BUILTIN_FILE]):
        if candidate and candidate.is_file():
            with candidate.open("rb") as fh:
                catalog = parse_catalog(tomllib.load(fh))
            if not path and candidate == BUILTIN_FILE:
                catalog = catalog.for_base(base)
            # El instalador solo ve lo que se ofrece; el builder (con path) lo ve todo.
            return catalog if path else catalog.offered()
    return Catalog()
