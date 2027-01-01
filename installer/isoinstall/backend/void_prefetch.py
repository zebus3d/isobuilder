"""Bajar en paralelo los paquetes de Void antes de xbps-install.

xbps descarga los paquetes de uno en uno, y un Plasma son ~600 paquetes (1,5 GB): con muchos
ficheros pequeños, casi todo el tiempo se va en esperar a cada uno. Aquí se pide a xbps la lista
(«xbps-install -n»: paquete, arquitectura, repo y tamaño) y se bajan los .xbps y sus .sig2 con
curl, varios a la vez, a la caché de xbps. Luego xbps-install ve que ya están y solo comprueba la
firma de cada uno contra el índice del repo, así que un fichero malo no se instala: se borra y
xbps lo vuelve a bajar.

Si algo falla aquí no pasa nada: xbps-install baja lo que falte, como siempre. Por eso este paso
nunca aborta la instalación (en el plan va con check=False).

Uso (lo llaman plan_void.py en el live y core/void/build.py en el builder):
  python3 -m isoinstall.backend.void_prefetch --xbps xbps-install --root /mnt \\
      --cache /mnt/var/cache/xbps [-C confdir] -R repo... -- paquete...
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

PARALLEL = 8          # medido: 200 MB de paquetes, 42-66 s de uno en uno y 20 s con 8 a la vez
ACTIONS = {"install", "update"}
MEASURE_FROM = 20 * 1024**2   # por menos, no vale la pena medir (lo que tarda la medición)

# xbps-static (musl) usa SSL_CA_CERT_FILE, de libfetch, para leer el bundle de CA del sistema;
# sin ella no valida TLS en Fedora y otras distros donde /etc/ssl/certs no tiene los enlaces de Void.
CA_BUNDLES = ("/etc/ssl/certs/ca-certificates.crt", "/etc/pki/tls/certs/ca-bundle.crt",
              "/etc/pki/ca-trust/extracted/pem/tls-ca-bundle.pem", "/etc/ssl/cert.pem")


def xbps_env(env: dict[str, str]) -> dict[str, str]:
    out = dict(env)
    if "SSL_CA_CERT_FILE" not in out:
        bundle = next((p for p in CA_BUNDLES if Path(p).is_file()), None)
        if bundle:
            out["SSL_CA_CERT_FILE"] = bundle
    return out


@dataclass(frozen=True)
class Item:
    pkgver: str
    arch: str
    repo: str
    size: int

    @property
    def filename(self) -> str:
        return f"{self.pkgver}.{self.arch}.xbps"


def parse_transaction(text: str) -> list[Item]:
    """La salida de «xbps-install -n»: «pkgver acción arch repo [tamaño_instalado] tamaño_descarga».
    Solo lo que se baja de internet (los repos locales no hacen falta)."""
    items = []
    for line in text.splitlines():
        parts = line.split()
        # Los metapaquetes (base-system, linux…) ocupan 0 instalados y xbps se salta esa columna:
        # el tamaño de la descarga es siempre la última.
        if len(parts) < 5 or parts[1] not in ACTIONS:
            continue
        if not parts[3].startswith(("https://", "http://")):
            continue
        try:
            size = int(parts[-1])
        except ValueError:
            continue
        items.append(Item(parts[0], parts[2], parts[3], size))
    return items


def missing(items: list[Item], cache: Path) -> list[Item]:
    return [i for i in items
            if not ((cache / i.filename).is_file() and (cache / (i.filename + ".sig2")).is_file())]


def on_mirror(repo: str, mirror: str | None) -> str:
    """La misma ruta de repo («/current/nonfree») en otro mirror."""
    i = repo.find("/current")
    return repo if mirror is None or i < 0 else mirror.rstrip("/") + repo[i:]


def curl_config(items: list[Item], dest: Path, mirrors: list[str] | None = None) -> str:
    """Los paquetes, de los grandes a los pequeños (los grandes no quedan para el final) y en
    rueda entre los mirrors, si se dan; si no, del repo de cada uno."""
    def q(s: str) -> str:
        return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'
    lines = []
    for k, i in enumerate(sorted(items, key=lambda i: -i.size)):
        repo = on_mirror(i.repo, mirrors[k % len(mirrors)] if mirrors else None)
        for name in (i.filename, i.filename + ".sig2"):
            lines += [f"url = {q(repo.rstrip('/') + '/' + name)}", f"output = {q(str(dest / name))}"]
    return "\n".join(lines) + "\n"


def keep_good(items: list[Item], tmp: Path, cache: Path) -> int:
    """Pasa a la caché solo los paquetes completos (tamaño del índice) y con su firma."""
    moved = 0
    for i in items:
        pkg, sig = tmp / i.filename, tmp / (i.filename + ".sig2")
        if not (pkg.is_file() and sig.is_file() and sig.stat().st_size > 0):
            continue
        if i.size and pkg.stat().st_size != i.size:
            continue
        shutil.move(sig, cache / sig.name)
        shutil.move(pkg, cache / pkg.name)
        moved += 1
    return moved


def transaction(xbps: str, root: str, repos: list[str], conf: str | None, packages: list[str],
                env: dict) -> list[Item]:
    base = [xbps, "-r", root, *(["-C", conf] if conf else [])]
    for r in repos:
        base += ["-R", r]
    subprocess.run([*base, "-S"], env=env, check=True, stdout=subprocess.DEVNULL,
                   stdin=subprocess.DEVNULL)
    out = subprocess.run([*base, "-n", "-y", *packages], env=env, check=True, text=True,
                         stdout=subprocess.PIPE, stdin=subprocess.DEVNULL).stdout
    return parse_transaction(out)


def _curl(items: list[Item], tmp: Path, parallel: int, mirrors: list[str] | None) -> None:
    cfg = tmp / "curl.cfg"
    cfg.write_text(curl_config(items, tmp, mirrors))
    subprocess.run(["curl", "-sS", "--fail", "--parallel", "--parallel-max", str(parallel),
                    "--retry", "3", "--connect-timeout", "20", "-K", str(cfg)],
                   stdin=subprocess.DEVNULL, check=False)
    cfg.unlink()


def fetch(items: list[Item], cache: Path, parallel: int = PARALLEL,
          mirrors: list[str] | None = None) -> int:
    """Baja a la caché; con varios mirrors, lo que falle en uno (atrasado, 429…) se reintenta
    una vez en el repo que dio xbps."""
    cache.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".prefetch-", dir=cache) as tmp_s:
        tmp = Path(tmp_s)
        _curl(items, tmp, parallel, mirrors)
        got = keep_good(items, tmp, cache)
        if mirrors and len(mirrors) > 1:
            left = missing(items, cache)
            if left:
                _curl(left, tmp, min(parallel, 4), None)
                got += keep_good(left, tmp, cache)
        return got


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="void_prefetch")
    ap.add_argument("--xbps", default="xbps-install")
    ap.add_argument("--root", required=True)
    ap.add_argument("--cache", required=True)
    ap.add_argument("-C", dest="conf")
    ap.add_argument("-R", dest="repos", action="append", default=[])
    ap.add_argument("--parallel", type=int, default=PARALLEL)
    ap.add_argument("--measure", action="store_true",
                    help="medir los mirrors (o usar la medición reciente) y repartir entre ellos")
    ap.add_argument("--country", default="")
    ap.add_argument("packages", nargs="+")
    a = ap.parse_args(argv)
    if shutil.which("curl") is None:
        print("void_prefetch: no está curl; xbps bajará los paquetes él solo")
        return 0
    env = xbps_env({**os.environ, "XBPS_ARCH": os.environ.get("XBPS_ARCH", "x86_64")})
    try:
        items = transaction(a.xbps, a.root, a.repos, a.conf, a.packages, env)
    except (OSError, subprocess.CalledProcessError) as exc:
        print(f"void_prefetch: no se pudo calcular la lista de paquetes ({exc}); "
              "xbps los bajará él solo")
        return 0
    cache = Path(a.cache)
    todo = missing(items, cache)
    total = sum(i.size for i in todo)
    parallel, mirrors = a.parallel, None
    if a.measure and total >= MEASURE_FROM:
        from .void_mirrors import live
        try:
            state = live(a.country, reuse=True)
            parallel, mirrors = int(state["workers"]), list(state["mirrors"])
        except (OSError, ValueError, KeyError) as exc:
            print(f"void_prefetch: no se pudieron medir los mirrors ({exc})")
    where = f" entre {len(mirrors)} mirrors" if mirrors and len(mirrors) > 1 else ""
    print(f"Bajando {len(todo)} paquetes ({total / 1024**2:.0f} MiB) de {len(items)}, "
          f"{parallel} a la vez{where}", flush=True)
    start = time.monotonic()
    got = fetch(todo, cache, parallel, mirrors) if todo else 0
    secs = max(time.monotonic() - start, 0.001)
    if todo:
        print(f"En {secs:.0f} s ({total / 1e6 / secs:.1f} MB/s)")
    print(f"Listos {got} de {len(todo)}" + ("" if got == len(todo) else "; xbps bajará el resto"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
