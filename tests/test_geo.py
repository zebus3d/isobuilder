"""Ubicación por GeoIP: lo que se deduce de la zona horaria y cómo lo aplica el instalador."""

import io
import json

from textual.widgets import Select

from isoinstall.app import IsoInstallApp, demo_hardware, initial_config
from isoinstall.backend import geo
from isoinstall.backend.catalog import load_catalog

LOCALES = ["es_ES.UTF-8", "es_PY.UTF-8", "es_MX.UTF-8", "en_GB.UTF-8", "pt_BR.UTF-8"]
XKB = ["es", "latam", "gb", "br", "us"]
KEYMAPS = ["es", "la-latin1", "uk", "br-abnt2", "us"]
COUNTRIES = ["", "Spain", "Mexico", "United Kingdom", "Brazil"]


def test_guess_from_timezone():
    g = geo.guess("America/Asuncion", LOCALES, XKB, KEYMAPS, COUNTRIES)
    assert (g.country_code, g.locale, g.xkb_layout, g.keymap) == ("PY", "es_PY.UTF-8", "latam", "la-latin1")
    assert g.country == ""                     # sin mirrors en la lista: los de todo el mundo
    g = geo.guess("Europe/London", LOCALES, XKB, KEYMAPS, COUNTRIES)
    assert (g.locale, g.xkb_layout, g.keymap, g.country) == ("en_GB.UTF-8", "gb", "uk", "United Kingdom")
    g = geo.guess("Atlantic/Canary", LOCALES, XKB, KEYMAPS, COUNTRIES)
    assert (g.country_code, g.country, g.locale) == ("ES", "Spain", "es_ES.UTF-8")


def test_lookup_validates_the_answer(monkeypatch):
    def fake(body):
        return lambda req, timeout: io.BytesIO(body)
    monkeypatch.setattr(geo.urllib.request, "urlopen", fake(json.dumps({"time_zone": "Europe/Madrid"}).encode()))
    assert geo.lookup() == "Europe/Madrid"
    monkeypatch.setattr(geo.urllib.request, "urlopen", fake(b'{"time_zone": "Marte/Base"}'))
    assert geo.lookup() == ""
    monkeypatch.setattr(geo.urllib.request, "urlopen", fake(b"<html>"))
    assert geo.lookup() == ""

    def offline(req, timeout):
        raise OSError("sin red")
    monkeypatch.setattr(geo.urllib.request, "urlopen", offline)
    assert geo.lookup() == ""


def make(project_defaults):
    project = {"distro_name": "ZebusOS", "distro_id": "zebusos", "defaults": project_defaults}
    return IsoInstallApp(initial_config(project), demo_hardware(), load_catalog(), True, project)


async def test_distro_language_is_kept_and_offered_as_button():
    app = make({"locale": "es_ES.UTF-8", "xkb_layout": "es", "keymap": "es", "timezone": "Europe/Madrid"})
    async with app.run_test(size=(120, 40)) as pilot:
        app._go(1)
        await pilot.pause()
        app.apply_geo(geo.Guess("America/Asuncion", "PY", "", "es_PY.UTF-8", "latam", "la-latin1"))
        await pilot.pause()
        assert app.cfg.timezone == "America/Asuncion" and app.cfg.locale == "es_ES.UTF-8"
        assert app.query_one("#timezone", Select).value == "America/Asuncion"
        button = app.query_one("#geo-use")
        assert button.display
        button.press()
        await pilot.pause()
        assert (app.cfg.locale, app.cfg.xkb_layout) == ("es_PY.UTF-8", "latam")
        assert app.query_one("#locale", Select).value == "es_PY.UTF-8"


async def test_without_distro_language_everything_follows_location():
    app = make({})
    async with app.run_test(size=(120, 40)) as pilot:
        app.apply_geo(geo.Guess("Europe/London", "GB", "United Kingdom", "en_GB.UTF-8", "gb", "uk"))
        await pilot.pause()
        assert (app.cfg.locale, app.cfg.keymap, app.cfg.mirror_country) == ("en_GB.UTF-8", "uk", "United Kingdom")


async def test_manual_choice_is_not_overwritten():
    app = make({})
    async with app.run_test(size=(120, 40)) as pilot:
        app._go(1)
        await pilot.pause()
        app.query_one("#timezone", Select).value = "Europe/Paris"
        app.action_next()                            # salir del paso guarda (y marca «a mano»)
        await pilot.pause()
        app.apply_geo(geo.Guess("Europe/London", "GB", "United Kingdom", "en_GB.UTF-8", "gb", "uk"))
        await pilot.pause()
        assert app.cfg.timezone == "Europe/Paris" and app.region_locked
