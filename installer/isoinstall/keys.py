"""Atajos de teclado: la tecla es la inicial de la acción en el idioma de la interfaz.

«Salir» → Alt+S, «Atrás» → Alt+A; en inglés «Quit» sería Alt+Q sin tocar nada más. Se usa Alt
(como los aceleradores subrayados de los menús de escritorio) porque Ctrl+letra ya lo usan los
campos de texto (Ctrl+A inicio de línea, Ctrl+D borrar…) y las letras solas se escriben en ellos.
"""

from __future__ import annotations

import unicodedata

from textual.binding import Binding


def initial(label: str) -> str:
    """Primera letra de la etiqueta, en minúscula y sin tilde («Átras» → «a»)."""
    for ch in unicodedata.normalize("NFKD", label):
        if ch.isalpha():
            return ch.lower()
    raise ValueError(f"La etiqueta «{label}» no tiene ninguna letra para el atajo")


def key_name(label: str) -> str:
    """Cómo se escribe el atajo para quien lo lee: «Salir» → «Alt+S»."""
    return f"Alt+{initial(label).upper()}"


def hotkey(label: str, action: str, *, show: bool = True, priority: bool = False) -> Binding:
    return Binding(f"alt+{initial(label)}", action, label, key_display=key_name(label), show=show,
                   priority=priority)


def underline_initial(label: str) -> str:
    """La etiqueta de un botón con la inicial subrayada, para que se vea qué tecla lo pulsa."""
    for i, ch in enumerate(label):
        if ch.isalpha():
            return f"{label[:i]}[u]{ch}[/u]{label[i + 1:]}"
    return label
