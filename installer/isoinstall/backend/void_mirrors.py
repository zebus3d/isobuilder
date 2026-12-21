"""Mirrors de Void: de qué servidor baja el instalador y el sistema instalado.

La lista es la oficial de Void (/usr/share/xmirror/mirrors.lst de xmirror), solo los https.

Como en Arch (mirrors.py), se miden al instalar, en la máquina de quien instala:

    python -m isoinstall.backend.void_mirrors live [--reuse] [--conf DIR] [--multilib] [PAÍS]

  - se bajan a la vez el índice del repo (~2 MB) de los del país y de los tier 1 de Void, y se
    ordenan por velocidad; los que no responden o dan error (429: «demasiadas peticiones») fuera;
  - con los rápidos (los que dan al menos la mitad que el mejor, hasta 3), una rampa de 4, 8 y 16
    conexiones a la vez mientras la velocidad total suba un 15 %: eso decide cuántas descargas a
    la vez hace void_prefetch.py, repartidas entre ellos;
  - con --conf, los repos (main, nonfree y multilib) apuntando al más rápido van a DIR (el
    /etc/xbps.d del sistema nuevo): con ellos instala xbps-install y se queda el sistema.

xbps no tiene descargas en paralelo (ni opción para activarlas): las hace void_prefetch.py.
Si no se puede medir, el del país o, si no lo hay, Fastly (CDN con nodos por todo el mundo).
repo-default no se usa: responde 429 en cuanto se le piden varias cosas a la vez.
"""

from __future__ import annotations

import fcntl
import json
import subprocess
import sys
import threading
import time
from pathlib import Path

DEFAULT = "https://repo-fastly.voidlinux.org"

# (país en inglés, como lo da la ubicación del instalador; url sin la barra final)
BY_COUNTRY = [
    ('Finland', 'https://repo-fi.voidlinux.org'),   # Helsinki, Finland (tier 1)
    ('Germany', 'https://repo-de.voidlinux.org'),   # Frankfurt, Germany (tier 1)
    ('United States', 'https://mirrors.servercentral.com/voidlinux'),   # Chicago, USA (tier 1)
    ('Kazakhstan', 'https://mirror.ps.kz/voidlinux'),   # Almaty, Kazakhstan (tier 2)
    ('China', 'https://mirror.nju.edu.cn/voidlinux'),   # China (tier 2)
    ('China', 'https://mirrors.bfsu.edu.cn/voidlinux'),   # Beijing, China (tier 2)
    ('China', 'https://mirrors.cnnic.cn/voidlinux'),   # Beijing, China (tier 2)
    ('China', 'https://mirrors.tuna.tsinghua.edu.cn/voidlinux'),   # Beijing, China (tier 2)
    ('China', 'https://mirror.sjtu.edu.cn/voidlinux'),   # Shanghai, China (tier 2)
    ('Japan', 'https://repo.jing.rocks/voidlinux'),   # Tokyo, Japan (tier 2)
    ('Singapore', 'https://void.webconverger.org'),   # Singapore (tier 2)
    ('Denmark', 'https://mirrors.dotsrc.org/voidlinux'),   # Denmark (tier 2)
    ('Greece', 'https://ftp.cc.uoc.gr/mirrors/linux/voidlinux'),   # Greece (tier 2)
    ('Italy', 'https://voidlinux.mirror.garr.it'),   # Italy (tier 2)
    ('Netherlands', 'https://void.cijber.net'),   # Amsterdam, Netherlands (tier 2)
    ('Poland', 'https://void.sakamoto.pl'),   # Warsaw, Poland (tier 2)
    ('Russia', 'https://mirror.yandex.ru/mirrors/voidlinux'),   # Russia (tier 2)
    ('Sweden', 'https://ftp.lysator.liu.se/pub/voidlinux'),   # Sweden (tier 2)
    ('Sweden', 'https://mirror.accum.se/mirror/voidlinux'),   # Sweden (tier 2)
    ('Switzerland', 'https://mirror.puzzle.ch/voidlinux'),   # Bern, Switzerland (tier 2)
    ('United States', 'https://mirror.vofr.net/voidlinux'),   # Virginia, USA (tier 2)
    ('United States', 'https://mirror2.sandyriver.net/pub/voidlinux'),   # Kentucky, USA (tier 2)
    ('United States', 'https://mirror.clarkson.edu/voidlinux'),   # New York, USA (tier 2)
    ('Canada', 'https://mirror.0xem.ma/voidlinux'),   # Montreal, Canada (tier 2)
    ('Australia', 'https://mirror.aarnet.edu.au/pub/voidlinux'),   # Canberra, Australia (tier 2)
    ('Australia', 'https://ftp.swin.edu.au/voidlinux'),   # Melbourne, Australia (tier 2)
    ('Brazil', 'https://voidlinux.com.br/repo'),   # Ouro Preto, Brazil (tier 2)
]
# Los tier 1 de Void: los que siempre se miden, además de los del país.
TIER1 = ["https://repo-fastly.voidlinux.org", "https://repo-fi.voidlinux.org",
         "https://repo-de.voidlinux.org", "https://mirrors.servercentral.com/voidlinux"]

# Repos de Void que cuelgan de cada mirror (ruta tras la url).
MAIN, NONFREE = "current", "current/nonfree"
MULTILIB, MULTILIB_NONFREE = "current/multilib", "current/multilib/nonfree"


def mirror_for(country: str) -> str:
    c = (country or "").strip().lower()
    return next((url for name, url in BY_COUNTRY if name.lower() == c), DEFAULT)


def repo_urls(mirror: str, multilib: bool) -> list[str]:
    paths = [MAIN, NONFREE] + ([MULTILIB, MULTILIB_NONFREE] if multilib else [])
    return [f"{mirror}/{p}" for p in paths]


# --- medir los mirrors ---------------------------------------------------------------------------

STATE = Path("/tmp/isoinstall-void-mirrors.json")
LOCK = Path("/tmp/isoinstall-void-mirrors.lock")
REUSE_SECONDS = 2 * 3600
TEST_FILE = "current/x86_64-repodata"       # ~2 MB; está en todos los mirrors y siempre al día
TEST_MIN_BYTES = 512 * 1024
SPEED_SECONDS = 8
RAMP_SECONDS = 6
SPEED_REPEAT, RAMP_REPEAT = 2, 4     # ~4 y ~9 MB por conexión
DEFAULT_PARALLEL = 8
MAX_PARALLEL = 16          # repartidas entre pocos servidores: más no es de buen vecino
MIN_WORKERS, MIN_WORKERS_CDN = 4, 8
POOL = 3                   # entre cuántos mirrors se reparten las descargas
POOL_MIN_RATIO = 0.5       # solo los que dan al menos la mitad que el más rápido

# Nombres de los ficheros de Void (/usr/share/xbps.d/): con el mismo nombre en /etc/xbps.d, los
# sustituyen (manual de Void, «Changing mirrors»).
REPO_CONFS = [("00-repository-main.conf", MAIN), ("10-repository-nonfree.conf", NONFREE)]
MULTILIB_CONFS = [("10-repository-multilib.conf", MULTILIB),
                  ("10-repository-multilib-nonfree.conf", MULTILIB_NONFREE)]


def candidates(country: str) -> list[str]:
    c = (country or "").strip().lower()
    return list(dict.fromkeys([*(url for name, url in BY_COUNTRY if name.lower() == c), *TIER1]))


def repo_confs(mirror: str, multilib: bool) -> dict[str, str]:
    """{fichero de /etc/xbps.d: contenido} con los repos en ese mirror."""
    confs = REPO_CONFS + (MULTILIB_CONFS if multilib else [])
    return {name: f"# isoinstall: el mirror más rápido al instalar\nrepository={mirror}/{path}\n"
            for name, path in confs}


def _curl(url: str, seconds: float, repeat: int = 1) -> tuple[str, float, float]:
    """(código http, bytes, segundos de reloj) de bajar url `repeat` veces seguidas por la misma
    conexión (como curl con los paquetes; así no se mide sobre todo lo que se tarda en conectar),
    en `seconds` como mucho. El código es el peor; ("000", 0, 0) si no hay respuesta."""
    per = f"{max(seconds / repeat, 1):.1f}"      # --max-time de curl es por descarga
    argv = ["curl", "-s", "--max-time", per, "-w", "%{http_code} %{size_download}\\n"]
    for _ in range(repeat):
        argv += ["-o", "/dev/null", url]
    start = time.monotonic()
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=seconds + 10)
        rows = [ln.split() for ln in r.stdout.splitlines() if ln.strip()]
        size = sum(float(s) for _c, s in rows)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return "000", 0.0, 0.0
    if not rows:
        return "000", 0.0, 0.0
    # Cortada por --max-time a medias da 200 y lo bajado: vale para medir.
    code = next((c for c, _s in rows if c != "200"), "200")
    return code, size, time.monotonic() - start


def speed(mirror: str) -> float | None:
    """Bytes/s con una conexión, o None si no sirve (sin respuesta, error, 429…)."""
    code, size, secs = _curl(f"{mirror}/{TEST_FILE}", SPEED_SECONDS, SPEED_REPEAT)
    return size / secs if code == "200" and size >= TEST_MIN_BYTES and secs > 0 else None


def aggregate(mirrors: list[str], n: int) -> float | None:
    """Bytes/s en total con n conexiones a la vez repartidas entre los mirrors. Si alguna falla
    (un 429), None: con tantas, ya se les pide demasiado."""
    results: list[tuple[str, float, float]] = [("000", 0.0, 0.0)] * n

    def one(i: int) -> None:
        results[i] = _curl(f"{mirrors[i % len(mirrors)]}/{TEST_FILE}", RAMP_SECONDS, RAMP_REPEAT)

    threads = [threading.Thread(target=one, args=(i,), daemon=True) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    if any(code != "200" for code, _s, _t in results):
        return None
    wall = max(secs for _c, _s, secs in results)
    total = sum(size for _c, size, _t in results)
    return total / wall if wall > 0 else None


def rank(country: str, measure=speed) -> list[tuple[str, float]]:
    """Los candidatos que responden, del más rápido al más lento (medidos a la vez)."""
    cands = candidates(country)
    speeds: dict[str, float | None] = {}

    def one(m: str) -> None:
        speeds[m] = measure(m)

    threads = [threading.Thread(target=one, args=(m,), daemon=True) for m in cands]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return sorted(((m, s) for m, s in speeds.items() if s), key=lambda ms: -ms[1])


def measure(country: str, ramp=aggregate, measure_one=speed) -> dict:
    from .mirrors import RAMP_GAIN
    ranked = rank(country, measure_one)
    for m, s in ranked:
        print(f"  {m}: {s / 1_000_000:.1f} MB/s")
    if not ranked:
        fallback = DEFAULT
        print(f"No se pudo medir ningún mirror: se usa {fallback}")
        return {"mirrors": [fallback], "workers": DEFAULT_PARALLEL, "country": country,
                "time": time.time(), "measured": False}
    best = ranked[0][1]
    pool = [m for m, s in ranked if s >= best * POOL_MIN_RATIO][:POOL]
    workers, top = 1, best
    for n in (4, 8, MAX_PARALLEL):
        got = ramp(pool, n)
        if not got or got < top * RAMP_GAIN:
            break
        workers, top = n, got
    # La rampa mide ficheros de 2 MB; un sistema son cientos de paquetes pequeños, donde manda la
    # espera de cada uno y no el ancho de banda. Medido con paquetes de verdad: con Fastly (CDN),
    # 8 a la vez baja 200 MB en 20 s y de uno en uno en 42-66 s. Los demás son un servidor solo.
    workers = max(workers, MIN_WORKERS_CDN if pool[0] == DEFAULT else MIN_WORKERS)
    print(f"El más rápido: {pool[0]}. Descargas: {workers} a la vez entre {len(pool)} "
          f"mirror{'s' if len(pool) > 1 else ''} ({top / 1_000_000:.1f} MB/s en total)")
    return {"mirrors": pool, "workers": workers, "country": country, "time": time.time(),
            "measured": True}


def load_state(country: str | None = None, now: float | None = None) -> dict | None:
    """La última medición si es de hace menos de REUSE_SECONDS (y del país, si se da)."""
    try:
        state = json.loads(STATE.read_text())
    except (OSError, ValueError):
        return None
    age = (now or time.time()) - float(state.get("time", 0))
    if not (0 <= age < REUSE_SECONDS) or not state.get("mirrors"):
        return None
    if country is not None and state.get("country") != country:
        return None
    return state


def live(country: str, reuse: bool = False, conf: Path | None = None, multilib: bool = False) -> dict:
    LOCK.touch()
    with LOCK.open() as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)      # si otra medición está en marcha, se espera
        state = load_state(country) if reuse else None
        if state:
            print(f"Mirrors ya medidos para «{country or 'todo el mundo'}»: {state['mirrors'][0]}")
        else:
            print(f"Midiendo los mirrors de Void ({country or 'todo el mundo'} y los tier 1)…", flush=True)
            state = measure(country)
            STATE.write_text(json.dumps(state))
    if conf is not None:
        conf.mkdir(parents=True, exist_ok=True)
        for name, text in repo_confs(state["mirrors"][0], multilib).items():
            (conf / name).write_text(text)
        print(f"Repos en {conf}: {state['mirrors'][0]}")
    return state


def main(argv: list[str]) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="void_mirrors")
    ap.add_argument("cmd", choices=["live"])
    ap.add_argument("--reuse", action="store_true")
    ap.add_argument("--conf", type=Path)
    ap.add_argument("--multilib", action="store_true")
    ap.add_argument("country", nargs="?", default="")
    a = ap.parse_args(argv)
    try:
        live(a.country, a.reuse, a.conf, a.multilib)
    except OSError as exc:
        print(f"void_mirrors: {exc}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
