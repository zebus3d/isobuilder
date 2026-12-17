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
