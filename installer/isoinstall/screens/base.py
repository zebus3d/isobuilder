"""Base de los pasos del asistente."""

from __future__ import annotations

from typing import TYPE_CHECKING

from textual.containers import VerticalScroll
from textual.widgets import Static

if TYPE_CHECKING:
    from ..app import IsoInstallApp
    from ..backend.config import InstallConfig


class StepPanel(VerticalScroll):
    """Un paso del asistente. `load` lee la config al entrar; `save` la escribe al salir."""

    TITLE = ""
    HELP = ""

    def __init__(self) -> None:
        super().__init__(id=f"step-{self.step_id()}", classes="step")

    @classmethod
    def step_id(cls) -> str:
        return cls.__name__.removesuffix("Step").lower()

    @property
    def state(self) -> "IsoInstallApp":
        return self.app  # type: ignore[return-value]

    def heading(self) -> list[Static]:
        items = [Static(self.TITLE, classes="step-title")]
        if self.HELP:
            items.append(Static(self.HELP, classes="step-help"))
        return items

    def load(self, cfg: "InstallConfig") -> None:
        """Rellena los controles con la config actual."""

    def save(self, cfg: "InstallConfig") -> list[str]:
        """Guarda los controles en la config. Devuelve errores (vacío = se puede seguir)."""
        return []


def field_label(text: str, help_text: str = "") -> Static:
    label = Static(text, classes="field-label")
    if help_text:
        label.tooltip = help_text
    return label


def name_column(names, cap: int = 26) -> int:
    """Ancho de la columna de nombres de una lista «nombre  descripción»: todas las descripciones
    empiezan en la misma columna, y así se separan sin líneas en blanco. Un nombre más largo que
    el tope solo empuja su propia descripción."""
    from rich.cells import cell_len
    return min(cap, max((cell_len(n) for n in names), default=0)) + 2


def name_and_description(name: str, description: str, width: int) -> str:
    """Una línea en markup: el nombre en negrita, rellenado hasta width, y la descripción apagada."""
    from rich.cells import cell_len
    from rich.markup import escape
    pad = " " * max(2, width - cell_len(name))
    return f"[b]{escape(name)}[/b]{pad}[dim]{escape(description)}[/dim]"

