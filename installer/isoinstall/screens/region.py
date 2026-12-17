from __future__ import annotations

from textual.app import ComposeResult
from textual.containers import Horizontal
from textual.widgets import Button, Select, Static

from ..backend import sysdata
from .base import StepPanel, field_label


class RegionStep(StepPanel):
    TITLE = "Idioma y región"
    HELP = "Escribe con la lista abierta para saltar a una opción."

    def compose(self) -> ComposeResult:
        yield from self.heading()
        with Horizontal(id="geo-row", classes="notice"):
            yield Static("", id="geo-hint")
            yield Button("", id="geo-use", tooltip="Pone el idioma y los teclados de ese país.")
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

    FIELDS = (("#locale", "locale"), ("#xkb", "xkb_layout"), ("#keymap", "keymap"),
              ("#timezone", "timezone"), ("#country", "mirror_country"))

    def load(self, cfg) -> None:
        for wid, attr in self.FIELDS:
            _set(self.query_one(wid, Select), getattr(cfg, attr))
        self.loaded = {attr: self.query_one(wid, Select).value for wid, attr in self.FIELDS}
        self._hint(cfg)

    def _hint(self, cfg) -> None:
        """Qué se detectó por la conexión y, si idioma o teclado no coinciden, el botón."""
        g = self.state.geo
        row = self.query_one("#geo-row")
        row.display = g is not None
        if g is None:
            return
        where = g.country or g.country_code or g.timezone
        text = f"Por tu conexión estás en [b]{where}[/b] ({g.timezone})."
        if self.state.region_locked:
            text += " Has elegido la región a mano, así que no se ha cambiado nada."
        else:
            text += " La zona horaria ya está puesta."
        differs = (g.locale and g.locale != cfg.locale) or (g.xkb_layout and g.xkb_layout != cfg.xkb_layout)
        if differs:
            text += " Idioma y teclado siguen los de la distro."
        self.query_one("#geo-hint", Static).update(text)
        button = self.query_one("#geo-use", Button)
        button.display = bool(differs)
        button.label = f"Usar idioma y teclado de {g.country_code or where}"

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "geo-use":
            self.state.use_geo_language()
            self.state.region_locked = True
            self.load(self.state.cfg)

    def save(self, cfg) -> list[str]:
        now = {attr: self.query_one(wid, Select).value for wid, attr in self.FIELDS}
        if getattr(self, "loaded", None) and now != self.loaded:
            self.state.region_locked = True        # tocado a mano: GeoIP ya no lo cambia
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
