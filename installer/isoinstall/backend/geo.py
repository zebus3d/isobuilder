"""Ubicación aproximada por la conexión (GeoIP), como Calamares, para proponer región.

Se pregunta al servicio GeoIP de KDE (el mismo que usa Calamares): solo ve la IP pública y
devuelve la zona horaria. De ahí salen el país (tablas de tzdata), un idioma, un teclado y el
país de los mirrors. Todo es una sugerencia: sin red, o si el usuario ya eligió a mano, no se
cambia nada.
"""

from __future__ import annotations

import json
import urllib.request
import zoneinfo
from dataclasses import dataclass
from pathlib import Path

GEOIP_URL = "https://geoip.kde.org/v1/calamares"
ZONEINFO = Path("/usr/share/zoneinfo")

# Idioma por país cuando no es obvio (si no, el primero «xx_PP.UTF-8» de la lista del sistema).
LOCALE_FOR = {"ES": "es_ES", "MX": "es_MX", "AR": "es_AR", "CO": "es_CO", "CL": "es_CL", "PE": "es_PE",
              "VE": "es_VE", "EC": "es_EC", "UY": "es_UY", "PY": "es_PY", "BO": "es_BO", "CR": "es_CR",
              "US": "en_US", "GB": "en_GB", "IE": "en_IE", "CA": "en_CA", "AU": "en_AU", "NZ": "en_NZ",
              "FR": "fr_FR", "BE": "fr_BE", "CH": "de_CH", "DE": "de_DE", "AT": "de_AT", "IT": "it_IT",
              "PT": "pt_PT", "BR": "pt_BR", "NL": "nl_NL", "IN": "en_IN", "ZA": "en_ZA"}
LATAM = {"MX", "AR", "CO", "CL", "PE", "VE", "EC", "UY", "PY", "BO", "CR", "GT", "HN", "NI", "PA",
         "SV", "DO", "CU", "PR"}
# Teclado (XKB, consola) por país; si no está, se prueba el código del país en minúsculas.
KEYBOARD_FOR = {"ES": ("es", "es"), "US": ("us", "us"), "GB": ("gb", "uk"), "IE": ("ie", "uk"),
                "PT": ("pt", "pt-latin1"), "BR": ("br", "br-abnt2"), "FR": ("fr", "fr"),
                "BE": ("be", "be-latin1"), "CH": ("ch", "de_CH-latin1"), "DE": ("de", "de"),
                "AT": ("at", "de"), "IT": ("it", "it"), "NL": ("us", "us"), "CA": ("us", "us"),
                "AU": ("us", "us"), "NZ": ("us", "us"), "IN": ("us", "us"), "ZA": ("us", "us"),
                "JP": ("jp", "jp106"), **{c: ("latam", "la-latin1") for c in LATAM}}
# Nombres de tzdata que no coinciden con los de los mirrors de Arch.
MIRROR_NAME = {"GB": "United Kingdom", "US": "United States", "CZ": "Czechia", "KR": "South Korea",
               "TW": "Taiwan", "RU": "Russia"}


@dataclass
class Guess:
    timezone: str
    country_code: str = ""
    country: str = ""            # nombre en inglés (tzdata), el que entiende reflector
    locale: str = ""
    xkb_layout: str = ""
    keymap: str = ""


def lookup(timeout: float = 4.0) -> str:
    """Zona horaria según la IP pública, o "" si no hay red o la respuesta no vale."""
    try:
        req = urllib.request.Request(GEOIP_URL, headers={"User-Agent": "isoinstall"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read(4096).decode("utf-8", "replace"))
    except (OSError, ValueError):
        return ""
    tz = data.get("time_zone", "") if isinstance(data, dict) else ""
    return tz if isinstance(tz, str) and tz in zoneinfo.available_timezones() else ""


def _table(name: str) -> list[list[str]]:
    try:
        lines = (ZONEINFO / name).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    return [ln.split("\t") for ln in lines if ln and not ln.startswith("#")]


def country_of(tz: str) -> str:
    """Código de país de una zona horaria (zone.tab: uno por zona)."""
    for row in _table("zone.tab"):
        if len(row) >= 3 and row[2] == tz:
            return row[0]
    for row in _table("zone1970.tab"):
        if len(row) >= 3 and row[2] == tz:
            return row[0].split(",")[0]
    return ""


def country_name(code: str) -> str:
    for row in _table("iso3166.tab"):
        if len(row) >= 2 and row[0] == code:
            return row[1]
    return ""


def guess(tz: str, locales: list[str], xkb: list[str], keymaps: list[str],
          mirror_countries: list[str]) -> Guess:
    """Todo lo que se puede proponer a partir de la zona horaria, limitado a lo que existe."""
    code = country_of(tz)
    g = Guess(tz, code, MIRROR_NAME.get(code) or country_name(code))
    if not code:
        return g
    base = LOCALE_FOR.get(code)
    wanted = f"{base}.UTF-8" if base else ""
    g.locale = wanted if wanted in locales else next(
        (loc for loc in locales if loc.endswith(f"_{code}.UTF-8")), "")
    layout, keymap = KEYBOARD_FOR.get(code, (code.lower(), code.lower()))
    g.xkb_layout = layout if layout in xkb else ""
    g.keymap = keymap if keymap in keymaps else ""
    g.country = g.country if g.country in mirror_countries else ""
    return g
