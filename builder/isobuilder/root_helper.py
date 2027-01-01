#!/usr/bin/env python3
"""La única parte del builder que corre como root (vía sudo o pkexec).

Es un script independiente (sin importar nada del paquete) para que se pueda lanzar con
`pkexec /usr/bin/python3 -I root_helper.py …`, y valida todo lo que recibe: solo hace dos cosas.

  install-deps PAQUETE…                       pacman -S --needed --asdeps (para compilar AUR)
  mkarchiso WORKDIR OUTDIR UID GID            construye la ISO y devuelve la propiedad al usuario
  mklive WORKDIR OUTDIR UID GID               igual, para Void: void-mklive con WORKDIR/void/mklive.json
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

PKG_RE = re.compile(r"^[a-z0-9@._+-]+$")


def die(msg: str) -> None:
    print(f"root_helper: {msg}", file=sys.stderr)
    sys.exit(2)


def install_deps(pkgs: list[str]) -> int:
    if not pkgs:
        return 0
    bad = [p for p in pkgs if not PKG_RE.match(p)]
    if bad:
        die(f"nombres de paquete no válidos: {bad}")
    return subprocess.call(["pacman", "-S", "--needed", "--noconfirm", "--asdeps", *pkgs])


def _safe_dir(raw: str) -> Path:
    p = Path(raw)
    if not p.is_absolute():
        die(f"ruta no absoluta: {raw}")
    p = p.resolve()
    if p == Path("/") or len(p.parts) < 3:
        die(f"ruta demasiado general: {p}")
    return p


def mkarchiso(workdir: str, outdir: str, uid: str, gid: str) -> int:
    work, out = _safe_dir(workdir), _safe_dir(outdir)
    profile = work / "profile"
    if not (profile / "profiledef.sh").is_file():
        die(f"{profile} no es un perfil de archiso")
    if not (uid.isdigit() and gid.isdigit()):
        die("uid/gid no válidos")
    tmp = work / "archiso-tmp"
    if tmp.exists():
        shutil.rmtree(tmp)
    out.mkdir(parents=True, exist_ok=True)
    rc = subprocess.call(["mkarchiso", "-v", "-w", str(tmp), "-o", str(out), str(profile)])
    # Lo temporal es enorme y de root: se borra siempre; la ISO pasa a ser del usuario.
    shutil.rmtree(tmp, ignore_errors=True)
    for f in out.iterdir():
        os.chown(f, int(uid), int(gid))
    os.chown(out, int(uid), int(gid))
    return rc


# --- Void: void-mklive ---------------------------------------------------------------------------

NAME_RE = re.compile(r"^[A-Za-z0-9@._+-]+$")              # paquetes y servicios
CODE_RE = re.compile(r"^[A-Za-z0-9_.@-]+$")                # teclado, idioma
TITLE_RE = re.compile(r"^[\w .()-]{1,64}$")                # sin | ni & (mklive lo pasa a sed)
CMDLINE_RE = re.compile(r"^[A-Za-z0-9_.=/ -]{0,200}$")
VOID_REPO_RE = re.compile(r"^https://repo-default\.voidlinux\.org/current(/[a-z]+)*$")
FLAG_VALUES = {"-a": {"x86_64"}, "-e": {"/bin/zsh", "/bin/bash"}, "-s": {"xz", "zstd", "gzip"},
               "-i": {"xz", "lz4", "gzip"}}
# xbps-static usa la variable SSL_CA_CERT_FILE de libfetch; sin ella, en Fedora no valida TLS.
CA_BUNDLES = ("/etc/ssl/certs/ca-certificates.crt", "/etc/pki/tls/certs/ca-bundle.crt",
              "/etc/pki/ca-trust/extracted/pem/tls-ca-bundle.pem", "/etc/ssl/cert.pem")


def ssl_ca_bundle() -> str | None:
    return next((p for p in CA_BUNDLES if Path(p).is_file()), None)


def _under(raw: str, *roots: Path) -> str:
    p = _safe_dir(raw)
    if not any(p == r or p.is_relative_to(r) for r in roots):
        die(f"ruta fuera del proyecto: {raw}")
    return str(p)


def mklive_argv(job: dict, work: Path, out: Path) -> list[str]:
    """Revisa uno a uno los argumentos que preparó el builder (core/void/live.py)."""
    args = job.get("args")
    if not isinstance(args, list) or len(args) % 2 or not all(isinstance(a, str) for a in args):
        die("mklive.json: args no válidos")
    checked: list[str] = []
    for flag, value in zip(args[::2], args[1::2]):
        if "\n" in value or "\0" in value:
            die(f"valor no válido para {flag}")
        if flag in FLAG_VALUES:
            ok = value in FLAG_VALUES[flag]
        elif flag == "-r":
            ok = bool(VOID_REPO_RE.match(value)) or bool(_under(value, work))
        elif flag in ("-c", "-H", "-I"):
            ok = bool(_under(value, work))
        elif flag == "-o":
            ok = value.endswith(".iso") and bool(_under(value, out))
        elif flag in ("-p", "-S"):
            ok = all(NAME_RE.match(n) for n in value.split())
        elif flag in ("-k", "-l"):
            ok = bool(CODE_RE.match(value))
        elif flag == "-T":
            ok = bool(TITLE_RE.match(value))
        elif flag == "-C":
            ok = bool(CMDLINE_RE.match(value))
        else:
            ok = False
        if not ok:
            die(f"mklive.json: {flag} {value!r} no se acepta")
        checked += [flag, value]
    return checked


def _chown_tree(path: Path, uid: int, gid: int) -> None:
    if not path.exists():
        return
    os.lchown(path, uid, gid)
    for root, dirs, files in os.walk(path):
        for name in dirs + files:
            os.lchown(os.path.join(root, name), uid, gid)


def mklive(workdir: str, outdir: str, uid: str, gid: str) -> int:
    work, out = _safe_dir(workdir), _safe_dir(outdir)
    if not (uid.isdigit() and gid.isdigit()):
        die("uid/gid no válidos")
    script_dir = work / "void" / "mklive"
    xbps_bin = work / "void-tools" / "xbps" / "usr" / "bin"
    if not (script_dir / "mklive.sh").is_file() or not (xbps_bin / "xbps-install").is_file():
        die(f"{work} no tiene void-mklive y xbps preparados")
    try:
        job = json.loads((work / "void" / "mklive.json").read_text())
    except (OSError, ValueError) as exc:
        die(f"no se puede leer mklive.json: {exc}")
    argv = mklive_argv(job, work, out)
    # Lo de -I va a la ISO tal cual (con dueño y permisos): una copia de root, no la del usuario.
    if "-I" in argv:
        i = argv.index("-I") + 1
        src = Path(argv[i])
        staged = work / "void" / "include-root"
        if staged.exists():
            shutil.rmtree(staged)
        shutil.copytree(src, staged, symlinks=True)
        _chown_tree(staged, 0, 0)
        argv[i] = str(staged)
    out.mkdir(parents=True, exist_ok=True)
    # XBPS_ARCH: xbps-static es musl y, sin esto, mklive cree que el equipo es x86_64-musl y le
    # instala herramientas (mksquashfs, xorriso) de musl, que no funcionan en un Linux con glibc.
    env = {**os.environ, "PATH": f"{xbps_bin}:{os.environ.get('PATH', '/usr/bin:/bin')}",
           "XBPS_ARCH": "x86_64"}
    bundle = ssl_ca_bundle()
    if bundle:
        env.setdefault("SSL_CA_CERT_FILE", bundle)
    rc = subprocess.call(["bash", "./mklive.sh", *argv], cwd=script_dir, env=env)
    shutil.rmtree(work / "void" / "include-root", ignore_errors=True)
    # Lo que mklive deja (la caché de paquetes, la ISO) vuelve a ser del usuario.
    for path in (work / "void-tools", script_dir):
        _chown_tree(path, int(uid), int(gid))
    for f in out.iterdir():
        os.chown(f, int(uid), int(gid))
    os.chown(out, int(uid), int(gid))
    return rc


def main(argv: list[str]) -> int:
    if os.geteuid() != 0:
        die("hay que ejecutarlo como root")
    if not argv:
        die("falta la orden")
    cmd, args = argv[0], argv[1:]
    if cmd == "install-deps":
        return install_deps(args)
    if cmd == "mkarchiso" and len(args) == 4:
        return mkarchiso(*args)
    if cmd == "mklive" and len(args) == 4:
        return mklive(*args)
    die(f"orden no válida: {cmd}")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
