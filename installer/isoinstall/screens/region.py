from __future__ import annotations

from textual.app import ComposeResult
from textual.widgets import Select

from ..backend import sysdata
from .base import StepPanel, field_label


class RegionStep(StepPanel):
    TITLE = "Idioma y región"
    HELP = "Escribe con la lista abierta para saltar a una opción."

    def compose(self) -> ComposeResult:
        yield from self.heading()
        yield field_label("Idioma del sistema")
        yield Select([(loc, loc) for loc in sysdata.locales()], id="locale", allow_blank=False)
        yield field_label("Teclado en el escritorio", "Distribución XKB para X11 y Wayland.")
        yield Select([(f"{d} ({c})", c) for c, d in sysdata.xkb_layouts()], id="xkb", allow_blank=False)
        yield field_label("Teclado en la consola", "Para la pantalla de texto (TTY) y el arranque.")
        yield Select([(k, k) for k in sysdata.console_keymaps()], id="keymap", allow_blank=False)
        yield field_label("Zona horaria")
        yield Select([(z, z) for z in sysdata.timezones()], id="timezone", allow_blank=False)
        yield field_label("País para los servidores de descarga",
                          "Se eligen los mirrors más rápidos de ese país. Vacío: los de todo el mundo.")
        yield Select([(c or "Todo el mundo", c) for c in sysdata.COUNTRIES], id="country", allow_blank=False)

    def load(self, cfg) -> None:
        _set(self.query_one("#locale", Select), cfg.locale)
        _set(self.query_one("#xkb", Select), cfg.xkb_layout)
        _set(self.query_one("#keymap", Select), cfg.keymap)
        _set(self.query_one("#timezone", Select), cfg.timezone)
        _set(self.query_one("#country", Select), cfg.mirror_country)

    def save(self, cfg) -> list[str]:
        cfg.locale = self.query_one("#locale", Select).value
        cfg.xkb_layout = self.query_one("#xkb", Select).value
        cfg.keymap = self.query_one("#keymap", Select).value
        cfg.timezone = self.query_one("#timezone", Select).value
        cfg.mirror_country = self.query_one("#country", Select).value
        return []


def _set(select: Select, value) -> None:
    """Pone el valor si está entre las opciones (si no, deja el primero)."""
    try:
        select.value = value
    except Exception:  # noqa: BLE001 - InvalidSelectValueError según versión
        pass
