"""Etiquetas (nombres) de los sistemas de ficheros: qué admite cada uno y cómo se cambian."""

from __future__ import annotations

import re

from .actions import Cmd

# Longitud máxima, en bytes.
MAX_LEN = {"ext4": 16, "btrfs": 255, "xfs": 12, "vfat": 11, "swap": 15}

# La que se pone al formatear si no se elige otra.
DEFAULTS = {"/": "root", "/home": "home", "/efi": "EFI", "/boot": "boot", "/var": "var", "swap": "swap"}


def normalize(fs: str, label: str) -> str:
    label = label.strip()
    return label.upper() if fs == "vfat" else label


def default_label(mountpoint: str, fs: str) -> str:
    return normalize(fs, DEFAULTS.get(mountpoint, ""))


def label_error(fs: str, label: str) -> str:
    """Vacío si vale; si no, qué le pasa (para la persona)."""
    if not label:
        return ""
    limit = MAX_LEN.get(fs, 11)
    if len(label.encode()) > limit:
        return f"La etiqueta de la partición es demasiado larga: en {fs} caben {limit} caracteres."
    allowed = r"[A-Za-z0-9_][A-Za-z0-9 _-]*" if fs == "vfat" else r"\w[\w .+@-]*"
    if fs == "xfs" and " " in label:
        return "La etiqueta de la partición no puede llevar espacios en xfs."
    if not re.fullmatch(allowed, label):
        return "La etiqueta de la partición solo puede llevar letras, números, espacios, - y _."
    return ""


def relabel_cmd(fs: str, path: str, label: str) -> Cmd | None:
    """Cambia la etiqueta sin tocar los datos (con la partición desmontada). No es imprescindible
    para arrancar (el fstab va por UUID): si falla, la instalación sigue."""
    argv = {"ext4": ("e2label", path, label),
            "btrfs": ("btrfs", "filesystem", "label", path, label),
            "xfs": ("xfs_admin", "-L", label, path),
            "vfat": ("fatlabel", path, label),
            "swap": ("swaplabel", "-L", label, path)}.get(fs)
    return Cmd(*argv, check=False) if argv else None
