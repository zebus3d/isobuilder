"""Escritura mínima de TOML (tomllib solo lee). Cubre lo que usan proyecto y catálogo."""

from __future__ import annotations

import json
from pathlib import Path

from .project import Project


def value(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, str):
        return json.dumps(v, ensure_ascii=False)       # cadena básica TOML == cadena JSON
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(value(x) for x in v) + "]"
    if isinstance(v, dict):
        return "{ " + ", ".join(f"{_key(k)} = {value(x)}" for k, x in v.items()) + " }"
    raise TypeError(f"Tipo no soportado en TOML: {type(v)}")


def _key(k: str) -> str:
    return k if k.replace("_", "").replace("-", "").isalnum() else json.dumps(k, ensure_ascii=False)


def table(name: str, data: dict, comment: str = "") -> str:
    lines = ([f"# {comment}"] if comment else []) + [f"[{name}]"]
    lines += [f"{_key(k)} = {value(v)}" for k, v in data.items()]
    return "\n".join(lines) + "\n"


def project_to_toml(p: Project) -> str:
    rel = lambda path: str(path.relative_to(p.root)) if path.is_relative_to(p.root) else str(path)  # noqa: E731
    parts = [
        "# Proyecto de isobuilder (guardado desde la aplicación).\n",
        table("distro", {"base": p.base, "name": p.name, "id": p.id, "version": p.version, "publisher": p.publisher,
                         **({"label": p.label} if p.label else {})}),
        table("live", {"desktop": p.live_desktop, "keymap": p.live_keymap, "xkb_layout": p.live_xkb_layout,
                       "packages": p.live_packages, "services": p.services_live},
              "Entorno live de la ISO"),
        table("installer.defaults", p.installer_defaults, "Valores iniciales del instalador"),
        table("installer.theme", p.installer_theme, "Colores del instalador"),
        table("aur", {"packages": p.aur_packages, "nvidia_legacy": p.nvidia_legacy},
              "Se compilan y van en el repo local de la ISO"),
        table("plasma", {"capture": p.plasma_capture, "profile_name": p.plasma_profile_name}),
        table("theme", {"colors": p.theme_colors, "icons": p.theme_icons,
                        "cursors": p.theme_cursors, "decoration": p.theme_decoration, "borders": p.theme_borders},
              "Aspecto de Plasma para todos los usuarios: lo vacío, de Brisa oscuro"),
        table("catalog", {"file": p.catalog_file}),
        table("post_install", {"scripts": [rel(s) for s in p.script_paths()]}),
        table("own", {"folder": p.own_folder, "pkgbuilds": p.own_pkgbuilds,
                      "not_default": p.own_not_default,
                      **({"remote_name": p.own_remote_name, "remote_url": p.own_remote_url,
                          "remote_key": p.own_remote_key} if p.own_remote_url else {})},
              "Tus propios programas: folder es la carpeta con todas tus recetas (PKGBUILD),\n"
              "# pkgbuilds las que van en la ISO y not_default las que el instalador ofrece sin\n"
              "# marcar. Las librerías que necesiten se añaden solas. remote_*: el repo de pacman\n"
              "# por internet (firmado) con el que el sistema instalado los actualiza"),
    ]
    return "\n".join(parts)


def save_project(p: Project) -> None:
    p.path.write_text(project_to_toml(p), encoding="utf-8")


def catalog_to_toml(catalog) -> str:
    out = ["# Catálogo de software: default = true → viene marcado de serie.\n"]
    for cat in catalog.categories:
        out.append(f"[[category]]\nid = {value(cat.id)}\nname = {value(cat.name)}\n")
        for it in cat.items:
            fields = {"id": it.id, "name": it.name, "description": it.description,
                      "packages": it.packages}
            if it.default:
                fields["default"] = True
            if it.aur:
                fields["aur"] = True
            if it.services:
                fields["services"] = it.services
            if it.repos:
                fields["repos"] = it.repos
            if it.flatpak:
                fields["flatpak"] = it.flatpak
            if it.group:
                fields["group"] = it.group
            if it.hidden:
                fields["hidden"] = True
            if it.void_packages is not None:
                fields["void_packages"] = it.void_packages
            if it.void_services is not None:
                fields["void_services"] = it.void_services
            if it.void_flatpak:
                fields["void_flatpak"] = it.void_flatpak
            if it.mime_defaults:
                fields["mime_defaults"] = it.mime_defaults
            out.append("[[category.item]]\n" + "\n".join(f"{k} = {value(v)}" for k, v in fields.items()) + "\n")
    return "\n".join(out)


def save_catalog(catalog, path: Path) -> None:
    path.write_text(catalog_to_toml(catalog), encoding="utf-8")
