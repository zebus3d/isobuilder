"""Mirrors y descargas de pacman ajustados a la conexión de quien instala.

    python -m isoinstall.backend.mirrors live [PAÍS]     en el live, antes de pacstrap
    python -m isoinstall.backend.mirrors live --reuse [PAÍS]   igual, pero si ya se midió hace
                                                         poco para ese país, no repite
    python -m isoinstall.backend.mirrors fetch PAQUETE…  justo antes de pacstrap
    python -m isoinstall.backend.mirrors target          en el sistema instalado, después

`live`: reflector mide los mirrors del país; si el país tiene pocos (Paraguay tiene uno), se
miden también los de todo el mundo, porque con uno solo todo se baja de ese servidor. Después
se prueba la velocidad bajando unos MB del más rápido y, a partir de ahí, una rampa: 4, 8, 16, 24
conexiones a la vez repartidas entre los mejores mirrors, mientras la velocidad total siga subiendo
(si apenas sube, la línea ya está saturada y más conexiones solo se pisan). Eso decide las
descargas en paralelo: las de `fetch` y, con tope, las de pacman. Todo va al pacman.conf del live
(lo usa pacstrap) y se apunta para `fetch` y `target`.

`fetch`: pacman baja cada paquete del PRIMER mirror (los demás solo si ese falla), así que sus
descargas en paralelo comparten un servidor. `fetch` resuelve los paquetes como lo hará pacstrap
y los baja a la caché del disco nuevo repartidos entre varios mirrors a la vez (cada conexión con
el suyo; las de los mirrors rápidos acaban antes y cogen más), comprobando el sha256 de la base
de datos. pacstrap encuentra los paquetes en la caché y solo baja lo que falte: si `fetch` falla
en algo, no se pierde nada.

El instalador lanza `live --reuse` en segundo plano en cuanto hay red, mientras se rellenan las
pantallas; el paso de instalar lo vuelve a lanzar con --reuse: espera a que acabe la medición
que esté en marcha (un cerrojo) y, si es del mismo país, no mide otra vez.

`target`: el pacman.conf instalado con Color, ILoveCandy y las mismas descargas en paralelo; y
si se tuvo que medir en todo el mundo, reflector.timer tampoco se limita al país.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import queue
import re
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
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
# Rampa de conexiones: se sube mientras la velocidad total gane al menos un 15 %.
RAMP = (4, 8, 16, 24)
RAMP_GAIN = 1.15
RAMP_SECONDS = 4
MIN_WORKERS = 3            # aunque la línea vaya justa: los paquetes pequeños esperan latencia
PACMAN_MAX_PARALLEL = 10   # pacman va a UN mirror: más conexiones a un solo servidor no es de buen vecino
FETCH_MIRRORS = 4          # entre cuántos mirrors se reparten las descargas
MIRROR_REPOS = ("core", "extra", "multilib")   # los que salen del mirrorlist (no el repo local)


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


def _aggregate(mirrors: list[str], n: int) -> float | None:
    """Velocidad total (bytes/s) con n conexiones a la vez, repartidas entre los mirrors."""
    urls = [mirrors[i % len(mirrors)].replace("$repo/os/$arch", "").rstrip("/") + "/" + SPEED_TEST_FILE
            for i in range(n)]
    procs = []
    try:
        for url in urls:
            procs.append(subprocess.Popen(
                ["curl", "-sL", "-o", "/dev/null", "--max-time", str(RAMP_SECONDS),
                 "-w", "%{http_code} %{size_download} %{time_total}", url],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True))
        total, wall = 0.0, 0.0
        for p in procs:
            out, _ = p.communicate(timeout=RAMP_SECONDS + 5)
            try:
                code, size, secs = out.split()
            except ValueError:
                continue
            if code == "200":
                total += float(size)
                wall = max(wall, float(secs))
    except (OSError, subprocess.TimeoutExpired):
        for p in procs:
            p.kill()
        return None
    return total / wall if total and wall else None


def choose_workers(measure, base: float | None) -> int | None:
    """Sube las conexiones (RAMP) mientras la velocidad total gane al menos un RAMP_GAIN; en
    cuanto deja de ganar, la línea (o los mirrors) están saturados y se queda el paso anterior.
    `measure(n)` da los bytes/s con n conexiones; `base`, los de una sola. None si no se pudo
    medir nada."""
    (best_n, best), measured = ((1, base) if base else (0, 0.0)), False
    for n in RAMP:
        speed = measure(n)
        if not speed:
            break
        measured = True
        if speed < best * RAMP_GAIN:
            break
        best_n, best = n, speed
    # Si la rampa no midió nada, no se sabe si la línea aguanta más: que decida parallel_for.
    return max(best_n, MIN_WORKERS) if measured and best_n else None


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
    print(f"Velocidad con una conexión: {speed / 1_000_000:.1f} MB/s" if speed
          else "No se pudo medir la velocidad con una conexión.")
    mirrors = found[:FETCH_MIRRORS]
    workers = choose_workers(lambda n: _aggregate(mirrors, n), speed) if mirrors else None
    if workers:
        parallel = min(workers, PACMAN_MAX_PARALLEL)
        print(f"Rampa entre {len(mirrors)} mirrors: {workers} descargas a la vez "
              f"(pacman, con un solo mirror: {parallel})")
    else:
        parallel = parallel_for(speed)
        print(f"No se pudo hacer la rampa: {parallel} descargas a la vez")
    LIVE_PACMAN_CONF.write_text(tune_pacman_conf(LIVE_PACMAN_CONF.read_text(), parallel))
    STATE.write_text(json.dumps({"parallel": parallel, "workers": workers or parallel, "scope": scope,
                                 "country": country, "time": time.time()}))
    return 0


# --- fetch: los paquetes de pacstrap, de varios mirrors a la vez ---------------------------------


def resolve(packages: list[str], cache: Path) -> list[tuple[str, str, str, int]]:
    """(repo, fichero, sha256, tamaño) de lo que bajaría pacstrap en un disco vacío: base de datos
    local vacía y las de sync del live (recién bajadas en el paso de preparar). Lo que ya esté
    en la caché sale con tamaño 0 y se salta."""
    with tempfile.TemporaryDirectory(prefix="isoinstall-db.") as tmp:
        (Path(tmp) / "local").mkdir()
        (Path(tmp) / "sync").symlink_to("/var/lib/pacman/sync")
        r = subprocess.run(["pacman", "--dbpath", tmp, "--cachedir", str(cache), "-Sp", "--noconfirm",
                            "--print-format", "%r %f %h %s", *packages],
                           capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip().splitlines()[-1:] or "pacman -Sp falló")
    out = []
    for line in r.stdout.splitlines():
        parts = line.split()
        if len(parts) == 4 and parts[0] in MIRROR_REPOS and parts[3].isdigit() and int(parts[3]) > 0:
            out.append((parts[0], parts[1], parts[2], int(parts[3])))
    return out


def _download(url: str, dest: Path, sha256: str) -> int:
    part = dest.with_name(dest.name + ".part")
    digest, size = hashlib.sha256(), 0
    req = urllib.request.Request(url, headers={"User-Agent": "isoinstall"})
    try:
        with urllib.request.urlopen(req, timeout=20) as resp, part.open("wb") as fh:
            while chunk := resp.read(256 * 1024):
                fh.write(chunk)
                digest.update(chunk)
                size += len(chunk)
        if digest.hexdigest() != sha256:
            raise ValueError("sha256 distinto")
        part.rename(dest)
    finally:
        part.unlink(missing_ok=True)
    return size


class _Fetcher:
    """N conexiones con un mirror cada una (en rueda); si un paquete falla en su mirror se prueba
    en los demás, y un mirror que falla 3 veces deja de usarse."""

    def __init__(self, mirrors: list[str], cache: Path, arch: str, download=_download):
        self.mirrors, self.cache, self.arch, self.download = mirrors, cache, arch, download
        self.lock = threading.Lock()
        self.fails = [0] * len(mirrors)
        self.per_mirror = [0] * len(mirrors)
        self.done_bytes = self.done_files = 0
        self.failed: list[str] = []

    def url(self, mirror: str, repo: str, filename: str) -> str:
        return mirror.replace("$repo", repo).replace("$arch", self.arch).rstrip("/") + "/" + filename

    def get(self, first: int, job: tuple[str, str, str, int]) -> None:
        repo, filename, sha, _ = job
        order = [(first + k) % len(self.mirrors) for k in range(len(self.mirrors))]
        for m in order:
            if self.fails[m] >= 3 and any(f < 3 for f in self.fails):
                continue
            try:
                size = self.download(self.url(self.mirrors[m], repo, filename), self.cache / filename, sha)
            except Exception:   # red, 404 de un mirror atrasado, sha256: se prueba en otro
                with self.lock:
                    self.fails[m] += 1
                continue
            with self.lock:
                self.done_bytes += size
                self.done_files += 1
                self.per_mirror[m] += size
            return
        with self.lock:
            self.failed.append(filename)

    def run(self, jobs: list[tuple[str, str, str, int]], workers: int, report=None) -> None:
        q: queue.Queue = queue.Queue()
        for job in sorted(jobs, key=lambda j: -j[3]):   # los grandes primero: no quedan para el final
            q.put(job)

        def worker(i: int) -> None:
            while True:
                try:
                    job = q.get_nowait()
                except queue.Empty:
                    return
                self.get(i % len(self.mirrors), job)

        threads = [threading.Thread(target=worker, args=(i,), daemon=True) for i in range(workers)]
        for t in threads:
            t.start()
        while any(t.is_alive() for t in threads):
            time.sleep(0.5)
            if report:
                report()


def fetch(packages: list[str], root: Path = TARGET) -> int:
    try:
        state = json.loads(STATE.read_text())
    except (OSError, ValueError):
        state = {}
    workers = int(state.get("workers") or state.get("parallel") or DEFAULT_PARALLEL)
    found = servers(LIVE_MIRRORLIST.read_text()) if LIVE_MIRRORLIST.exists() else []
    mirrors = [s for s in found if s.startswith(("https://", "http://"))][:FETCH_MIRRORS]
    if not mirrors:
        print("Sin mirrors en la lista: descarga pacstrap.")
        return 0
    cache = root / "var/cache/pacman/pkg"
    cache.mkdir(parents=True, exist_ok=True)
    try:
        jobs = resolve(packages, cache)
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
        print(f"No se pudo calcular la lista de paquetes ({exc}): descarga pacstrap.")
        return 0
    if not jobs:
        print("Nada que bajar de los mirrors.")
        return 0
    total = sum(j[3] for j in jobs)
    print(f"Bajando {len(jobs)} paquetes ({total / 1e6:.0f} MB) de {len(mirrors)} mirrors con "
          f"{workers} conexiones a la vez", flush=True)
    f = _Fetcher(mirrors, cache, os.uname().machine)
    start = last = time.monotonic()

    def report() -> None:
        nonlocal last
        now = time.monotonic()
        if now - last < 3:
            return
        last = now
        print(f"  {f.done_files}/{len(jobs)} paquetes, {f.done_bytes / 1e6:.0f}/{total / 1e6:.0f} MB, "
              f"{f.done_bytes / 1e6 / (now - start):.1f} MB/s", flush=True)

    f.run(jobs, workers, report)
    secs = max(time.monotonic() - start, 0.001)
    print(f"Bajados {f.done_files}/{len(jobs)} paquetes en {secs:.0f} s "
          f"({f.done_bytes / 1e6 / secs:.1f} MB/s)")
    for m, b in zip(mirrors, f.per_mirror):
        print(f"  {m.split('/')[2]}: {b / 1e6:.0f} MB")
    if f.failed:
        print(f"{len(f.failed)} no se pudieron bajar aquí: los baja pacstrap.")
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
    if argv[:1] == ["fetch"] and len(argv) > 1:
        return fetch(argv[1:])
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
