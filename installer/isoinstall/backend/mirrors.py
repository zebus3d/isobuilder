"""Mirrors y descargas de pacman ajustados a la conexión de quien instala.

    python -m isoinstall.backend.mirrors live [PAÍS]     en el live, antes de pacstrap
    python -m isoinstall.backend.mirrors live --reuse [PAÍS]   igual, pero si ya se midió hace
                                                         poco para ese país, no repite
    python -m isoinstall.backend.mirrors target          en el sistema instalado, después

`live`: reflector mide los mirrors del país; si el país tiene pocos (Paraguay tiene uno), se
miden también los de todo el mundo, porque con uno solo todo se baja de ese servidor. Después
se prueba la velocidad bajando unos MB del más rápido, y según eso se elige cuántas descargas
van en paralelo. Todo va al pacman.conf del live (lo usa pacstrap) y se apunta para `target`.

El instalador lanza `live --reuse` en segundo plano en cuanto hay red, mientras se rellenan las
pantallas; el paso de instalar lo vuelve a lanzar con --reuse: espera a que acabe la medición
que esté en marcha (un cerrojo) y, si es del mismo país, no mide otra vez.

`target`: el pacman.conf instalado con Color, ILoveCandy y las mismas descargas en paralelo; y
si se tuvo que medir en todo el mundo, reflector.timer tampoco se limita al país.
"""

from __future__ import annotations

import fcntl
import json
import re
import subprocess
import sys
import time
from pathlib import Path

LIVE_MIRRORLIST = Path("/etc/pacman.d/mirrorlist")
LIVE_PACMAN_CONF = Path("/etc/pacman.conf")
STATE = Path("/tmp/isoinstall-mirrors.json")
LOCK = Path("/tmp/isoinstall-mirrors.lock")
REUSE_SECONDS = 2 * 3600            # una medición de hace menos de 2 h sigue valiendo
TARGET = Path("/mnt")
MIN_COUNTRY_MIRRORS = 5
DEFAULT_PARALLEL = 5
# extra.db pesa unos 8 MB: bastante para medir, poco para esperar (máx. 8 s).
SPEED_TEST_FILE = "extra/os/x86_64/extra.db"
SPEED_TEST_SECONDS = 8


def mirror_args(country: str) -> list[str]:
    """Los 10 mirrors más rápidos ahora mismo, de los 25 sincronizados hace menos de 12 h (del país
    si lo hay, si no de todo el mundo). La velocidad se mide en paralelo y con timeouts cortos:
    tarda segundos, no minutos."""
    args = ["--country", country] if country else []
    return args + ["--protocol", "https", "--age", "12", "--latest", "25", "--fastest", "10",
                   "--sort", "rate", "--threads", "8", "--connection-timeout", "3",
                   "--download-timeout", "5"]


def servers(mirrorlist: str) -> list[str]:
    return [m.group(1).strip() for m in re.finditer(r"^\s*Server\s*=\s*(\S+)", mirrorlist, re.M)]


def parallel_for(bytes_per_second: float | None) -> int:
    """Descargas a la vez según la velocidad de UNA conexión al mirror más rápido. Con poca
    velocidad, más conexiones solo se reparten la misma línea; con mucha, ayudan con los cientos
    de paquetes pequeños, donde manda la latencia y no el ancho de banda."""
    if not bytes_per_second:
        return DEFAULT_PARALLEL
    mb = bytes_per_second / 1_000_000
    if mb < 1:
        return 3
    if mb < 5:
        return 5
    if mb < 15:
        return 8
    return 10


def tune_pacman_conf(text: str, parallel: int, candy: bool = True) -> str:
    """Color, ILoveCandy (la barra con el comecocos) y ParallelDownloads en [options]."""
    text = re.sub(r"^#\s*Color\s*$", "Color", text, flags=re.M)
    text, n = re.subn(r"^#?\s*ParallelDownloads\s*=.*$", f"ParallelDownloads = {parallel}", text,
                      flags=re.M)
    extra = [] if n else [f"ParallelDownloads = {parallel}"]
    if not re.search(r"^Color\s*$", text, re.M):
        extra.append("Color")
    if candy and not re.search(r"^ILoveCandy\s*$", text, re.M):
        extra.append("ILoveCandy")
    if extra:
        text, n = re.subn(r"^\[options\]\s*$", lambda m: m.group(0) + "\n" + "\n".join(extra),
                          text, count=1, flags=re.M)
        if not n:
            text = "[options]\n" + "\n".join(extra) + "\n" + text
    return text


def _reflector(country: str) -> str:
    try:
        r = subprocess.run(["reflector", *mirror_args(country)], capture_output=True, text=True,
                           timeout=180)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return r.stdout if r.returncode == 0 else ""


def _speed(server: str) -> float | None:
    url = server.replace("$repo/os/$arch", "").rstrip("/") + "/" + SPEED_TEST_FILE
    try:
        # -L: hay mirrors que redirigen (302) a su CDN. Si se corta por --max-time, lo bajado
        # hasta entonces vale igual para medir.
        r = subprocess.run(["curl", "-sL", "-o", "/dev/null", "--max-time", str(SPEED_TEST_SECONDS),
                            "-w", "%{http_code} %{size_download} %{speed_download}", url],
                           capture_output=True, text=True, timeout=SPEED_TEST_SECONDS + 5)
        code, size, speed = r.stdout.split()
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
    # Una página de error no mide nada: solo cuenta una descarga de verdad.
    return float(speed) if code == "200" and float(size) >= 512 * 1024 else None


def fresh_state(country: str, now: float | None = None) -> bool:
    """¿Hay una medición reciente y completa para ese país?"""
    try:
        state = json.loads(STATE.read_text())
    except (OSError, ValueError):
        return False
    age = (now or time.time()) - float(state.get("time", 0))
    return state.get("country") == country and 0 <= age < REUSE_SECONDS


def live(country: str, reuse: bool = False) -> int:
    LOCK.touch()
    with LOCK.open() as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)      # si otra medición está en marcha, se espera
        if reuse and fresh_state(country):
            print(f"Mirrors ya medidos para «{country or 'todo el mundo'}» mientras rellenabas "
                  "el instalador: no se repite.")
            return 0
        return _measure(country)


def _measure(country: str) -> int:
    listing, scope = (_reflector(country), "country") if country else ("", "world")
    if country:
        print(f"Mirrors de {country}: {len(servers(listing))}")
    if len(servers(listing)) < MIN_COUNTRY_MIRRORS:
        if country:
            print("Pocos en el país: se miden también los de todo el mundo.")
        world = _reflector("")
        # Los más rápidos del mundo primero (pacman tira sobre todo del primero) y detrás los
        # pocos del país, por si acaso.
        if servers(world):
            listing = world + "\n" + listing
            scope = "world"
    found = list(dict.fromkeys(servers(listing)))
    if found:
        LIVE_MIRRORLIST.write_text("# isoinstall: medidos al instalar con reflector\n"
                                   + "".join(f"Server = {s}\n" for s in found))
        print(f"{len(found)} mirrors; el primero: {found[0]}")
    else:
        print("reflector no respondió: se queda la lista de mirrors de la ISO.")
        found = servers(LIVE_MIRRORLIST.read_text()) if LIVE_MIRRORLIST.exists() else []
    speed = _speed(found[0]) if found else None
    parallel = parallel_for(speed)
    print(f"Velocidad: {speed / 1_000_000:.1f} MB/s → {parallel} descargas a la vez" if speed
          else f"No se pudo medir la velocidad: {parallel} descargas a la vez")
    LIVE_PACMAN_CONF.write_text(tune_pacman_conf(LIVE_PACMAN_CONF.read_text(), parallel))
    STATE.write_text(json.dumps({"parallel": parallel, "scope": scope, "country": country,
                                 "time": time.time()}))
    return 0


def target(root: Path = TARGET) -> int:
    try:
        state = json.loads(STATE.read_text())
    except (OSError, ValueError):
        state = {}
    parallel = int(state.get("parallel", DEFAULT_PARALLEL))
    conf = root / "etc/pacman.conf"
    conf.write_text(tune_pacman_conf(conf.read_text(), parallel))
    print(f"pacman: Color, ILoveCandy y {parallel} descargas a la vez")
    refl = root / "etc/xdg/reflector/reflector.conf"
    if state.get("scope") == "world" and refl.exists():
        refl.write_text("".join(ln for ln in refl.read_text().splitlines(keepends=True)
                                if not ln.startswith("--country")))
        print("reflector.timer: mirrors de todo el mundo (en el país hay muy pocos)")
    return 0


def main(argv: list[str]) -> int:
    if argv[:1] == ["live"]:
        rest = argv[1:]
        reuse = "--reuse" in rest
        rest = [a for a in rest if a != "--reuse"]
        return live(rest[0] if rest else "", reuse)
    if argv[:1] == ["target"]:
        return target()
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
