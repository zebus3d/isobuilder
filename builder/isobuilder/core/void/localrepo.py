"""El repo local de una ISO de Void: el instalador y, si se capturó, tu Plasma.

Son paquetes sin compilar nada (Python y ficheros de configuración), así que no hace falta
xbps-src: se monta su árbol de ficheros en work/void/pkg/<nombre> y xbps-create lo empaqueta;
xbps-rindex hace el índice. El repo va sin firmar: xbps acepta repos locales sin firma (solo
exige firma a los remotos). En la ISO viaja en /opt/<id>/repo, como en Arch.
"""

from __future__ import annotations

import shutil
import time
from pathlib import Path

from ..runner import Runner
from . import tools

# xbps-static es musl: sin XBPS_ARCH, el índice saldría para musl. Y SSL_CA_CERT_FILE, para que
# xbps encuentre las CA del sistema también fuera de Void (Fedora, Arch…).
ARCH_ENV = {"XBPS_ARCH": "x86_64", **tools.xbps_env()}

# Lo que el instalador necesita en el live (los nombres de Void de las dependencias de Arch).
ISOINSTALL_DEPENDS = ["python3", "python3-textual", "xtools-minimal", "gptfdisk", "btrfs-progs",
                      "dosfstools", "e2fsprogs", "xfsprogs", "util-linux", "pciutils", "iwd", "parted"]

LAUNCHER = """#!/bin/sh
exec python3 -I -c 'import sys; sys.path.insert(0, "/usr/lib/isoinstall"); from isoinstall.app import main; sys.exit(main())' "$@"
"""


def pkg_version(version: str) -> str:
    """xbps no admite «-» en la versión; la fecha detrás hace que cada build sea más nueva."""
    clean = version.replace("-", ".").replace("_", ".") or "0"
    return f"{clean}.{time.strftime('%Y%m%d.%H%M')}"


def _fresh(path: Path) -> Path:
    if path.exists():
        shutil.rmtree(path)
    path.mkdir(parents=True)
    return path


def prepare_isoinstall_tree(work: Path, installer_src: Path) -> Path:
    root = _fresh(work / "void" / "pkg" / "isoinstall")
    shutil.copytree(installer_src, root / "usr/lib/isoinstall/isoinstall",
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    launcher = root / "usr/bin/isoinstall"
    launcher.parent.mkdir(parents=True)
    launcher.write_text(LAUNCHER)
    launcher.chmod(0o755)
    return root


def prepare_plasma_tree(work: Path, captured: Path, distro_id: str) -> Path:
    """Igual que el paquete de Arch: skel → /etc/skel, assets → /usr/share/<id>, xdg → /etc/xdg."""
    root = _fresh(work / "void" / "pkg" / f"{distro_id}-plasma-config")
    for sub, dest in (("skel", "etc/skel"), ("assets", f"usr/share/{distro_id}"), ("xdg", "etc/xdg")):
        if (captured / sub).is_dir():
            shutil.copytree(captured / sub, root / dest, symlinks=True)
    return root


def create_package(r: Runner, xbps: Path, tree: Path, out_dir: Path, name: str, version: str,
                   desc: str, depends: list[str]) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    pkgver = f"{name}-{version}_1"
    r.run([str(xbps / "xbps-create"), "-q", "-A", "noarch", "-n", pkgver, "-s", desc[:80],
           "-D", " ".join(f"{d}>=0" for d in depends), str(tree)], cwd=out_dir, env=ARCH_ENV)
    return out_dir / f"{pkgver}.noarch.xbps"


def make_repo(r: Runner, xbps: Path, repo_dir: Path, packages: list[Path]) -> Path:
    if repo_dir.exists():
        shutil.rmtree(repo_dir)
    repo_dir.mkdir(parents=True)
    copies = []
    for p in packages:
        dest = repo_dir / p.name
        if not r.dry_run:
            shutil.copy2(p, dest)
        copies.append(str(dest))
    if copies:
        r.run([str(xbps / "xbps-rindex"), "-a", *copies], env=ARCH_ENV)
    return repo_dir
