"""Listas del sistema para las pantallas: idiomas, teclados, zonas horarias, países, red Wi-Fi.

Todo con respaldo: si falta un fichero (p. ej. al probar fuera de la ISO), se devuelve una lista
razonable en vez de fallar.
"""

from __future__ import annotations

import re
import socket
import subprocess
import time
import zoneinfo
from pathlib import Path

ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def locales() -> list[str]:
    try:
        lines = Path("/usr/share/i18n/SUPPORTED").read_text().splitlines()
        found = [ln.split()[0] for ln in lines if ln.endswith(" UTF-8")]
        if found:
            return found
    except OSError:
        pass
    return ["es_ES.UTF-8", "en_US.UTF-8", "en_GB.UTF-8", "fr_FR.UTF-8", "de_DE.UTF-8",
            "it_IT.UTF-8", "pt_PT.UTF-8", "pt_BR.UTF-8", "ca_ES.UTF-8", "gl_ES.UTF-8", "eu_ES.UTF-8",
            "es_MX.UTF-8", "es_AR.UTF-8"]


def console_keymaps() -> list[str]:
    base = Path("/usr/share/kbd/keymaps")
    names = sorted({p.name.removesuffix(".gz").removesuffix(".map") for p in base.rglob("*.map*")}) \
        if base.is_dir() else []
    return names or ["es", "la-latin1", "us", "uk", "fr", "de", "it", "pt-latin1", "br-abnt2"]


def xkb_layouts() -> list[tuple[str, str]]:
    """(código, descripción) de /usr/share/X11/xkb/rules/base.lst."""
    path = Path("/usr/share/X11/xkb/rules/base.lst")
    result: list[tuple[str, str]] = []
    try:
        section = ""
        for line in path.read_text().splitlines():
            if line.startswith("!"):
                section = line[1:].strip()
                continue
            if section == "layout" and line.strip():
                code, _, desc = line.strip().partition(" ")
                result.append((code, desc.strip()))
    except OSError:
        pass
    return result or [("es", "Spanish"), ("latam", "Spanish (Latin American)"), ("us", "English (US)"),
                      ("gb", "English (UK)"), ("fr", "French"), ("de", "German"), ("it", "Italian"),
                      ("pt", "Portuguese"), ("br", "Portuguese (Brazil)")]


def timezones() -> list[str]:
    return sorted(z for z in zoneinfo.available_timezones() if "/" in z and not z.startswith(("Etc/", "SystemV/")))


COUNTRIES = ["", "Spain", "Portugal", "France", "Germany", "Italy", "United Kingdom", "Netherlands",
             "Belgium", "Switzerland", "Austria", "Sweden", "Norway", "Denmark", "Finland", "Poland",
             "Czechia", "Ireland", "United States", "Canada", "Mexico", "Brazil", "Argentina", "Chile",
             "Colombia", "Ecuador", "Japan", "South Korea", "China", "Taiwan", "India", "Australia",
             "New Zealand", "South Africa"]


# --- red ---------------------------------------------------------------------------------------


def online(host: str = "archlinux.org", port: int = 443, timeout: float = 3) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def wifi_devices() -> list[str]:
    return sorted(p.parent.name for p in Path("/sys/class/net").glob("*/wireless"))


def _iwctl(*args: str, timeout: int = 30) -> subprocess.CompletedProcess:
    return subprocess.run(["iwctl", *args], capture_output=True, text=True, timeout=timeout)


def scan_wifi(device: str) -> list[tuple[str, str, str]]:
    """[(ssid, seguridad, señal)] ordenadas como las da iwd (mejor señal primero)."""
    _iwctl("station", device, "scan")
    time.sleep(3)
    out = ANSI.sub("", _iwctl("station", device, "get-networks").stdout)
    return parse_networks(out)


def parse_networks(text: str) -> list[tuple[str, str, str]]:
    nets = []
    started = False
    for line in text.splitlines():
        if set(line.strip()) <= {"-"} and line.strip():
            started = True
            continue
        if not started or not line.strip():
            continue
        cols = re.split(r"\s{2,}", line.strip().lstrip(">").strip())
        if len(cols) >= 3:
            nets.append((cols[0], cols[1], cols[2]))
    return nets


def connect_wifi(device: str, ssid: str, passphrase: str) -> tuple[bool, str]:
    args = ["--passphrase", passphrase] if passphrase else []
    res = _iwctl(*args, "station", device, "connect", ssid, timeout=40)
    if res.returncode != 0:
        return False, ANSI.sub("", res.stdout + res.stderr).strip() or "No se pudo conectar"
    for _ in range(10):
        if online():
            return True, "Conectado"
        time.sleep(1)
    return False, "Asociado a la red, pero sin salida a Internet todavía"


def memory_bytes() -> int:
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemTotal:"):
                return int(line.split()[1]) * 1024
    except OSError:
        pass
    return 0
