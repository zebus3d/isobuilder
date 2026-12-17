#!/usr/bin/env python3
"""La única parte del builder que corre como root (vía sudo o pkexec).

Es un script independiente (sin importar nada del paquete) para que se pueda lanzar con
`pkexec /usr/bin/python3 -I root_helper.py …`, y valida todo lo que recibe: solo hace dos cosas.

  install-deps PAQUETE…                       pacman -S --needed --asdeps (para compilar AUR)
  mkarchiso WORKDIR OUTDIR UID GID            construye la ISO y devuelve la propiedad al usuario
"""

from __future__ import annotations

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
    die(f"orden no válida: {cmd}")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
