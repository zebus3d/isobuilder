"""Las herramientas de Void que hacen falta para construir, bajadas a work/void-tools/.

Es lo que recomienda Void para construir desde otra distro: los binarios estáticos de xbps
(enlazados con musl, funcionan en cualquier Linux) y void-mklive, el script con el que Void hace
sus propias ISOs. Las dos van a una versión fija y comprobada: el tarball por su sha256 y
void-mklive por el commit. Si ya están, no se vuelven a bajar.
"""

from __future__ import annotations

import hashlib
import shutil
from pathlib import Path

from ..runner import BuildError, Runner

XBPS_STATIC = "xbps-static-static-0.59.2_1.x86_64-musl.tar.xz"
XBPS_STATIC_SHA256 = "7b861229717f0cadea1af049fa123d252d44b92e4534c0f1b6d1c16e3a103056"
XBPS_STATIC_URL = f"https://repo-default.voidlinux.org/static/{XBPS_STATIC}"
MKLIVE_REPO = "https://github.com/void-linux/void-mklive"
MKLIVE_COMMIT = "92e580a90a5e806649f95b772650f03a598c9f35"   # main del 2026-11-01

HOST_TOOLS = {"git": "git", "curl": "curl", "tar": "tar", "mkfs.vfat": "dosfstools",
              "mkfs.ext3": "e2fsprogs", "losetup": "util-linux"}

# xbps-static es musl y su libfetch busca las CA en un directorio con enlaces de c_rehash (como en
# Void), no en el bundle de Fedora. SSL_CA_CERT_FILE es la variable de libfetch (no la de OpenSSL)
# y con ella el bundle del sistema sirve en cualquier distro.
CA_BUNDLES = ("/etc/ssl/certs/ca-certificates.crt", "/etc/pki/tls/certs/ca-bundle.crt",
              "/etc/pki/ca-trust/extracted/pem/tls-ca-bundle.pem", "/etc/ssl/cert.pem")


def ca_bundle() -> str | None:
    return next((p for p in CA_BUNDLES if Path(p).is_file()), None)


def xbps_env(env: dict[str, str] | None = None) -> dict[str, str]:
    out = dict(env or {})
    bundle = ca_bundle()
    if bundle and "SSL_CA_CERT_FILE" not in out:
        out["SSL_CA_CERT_FILE"] = bundle
    return out


def tools_dir(work: Path) -> Path:
    return work / "void-tools"


def xbps_bin(work: Path) -> Path:
    return tools_dir(work) / "xbps" / "usr" / "bin"


def mklive_src(work: Path) -> Path:
    return tools_dir(work) / "void-mklive"


def check_host() -> list[str]:
    return [f"Falta {tool} (instala el paquete «{pkg}»)"
            for tool, pkg in HOST_TOOLS.items() if shutil.which(tool) is None]


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def ensure_xbps(r: Runner, work: Path) -> Path:
    dest = tools_dir(work) / "xbps"
    stamp = dest / ".isobuilder-version"
    if stamp.is_file() and stamp.read_text().strip() == XBPS_STATIC and (xbps_bin(work) / "xbps-install").is_file():
        r.emit("line", f"xbps-static ya está ({XBPS_STATIC})")
        return xbps_bin(work)
    tarball = tools_dir(work) / XBPS_STATIC
    tools_dir(work).mkdir(parents=True, exist_ok=True)
    r.run(["curl", "-fsSL", "--retry", "3", "-o", str(tarball), XBPS_STATIC_URL])
    if not r.dry_run:
        got = _sha256(tarball)
        if got != XBPS_STATIC_SHA256:
            tarball.unlink(missing_ok=True)
            raise BuildError(f"xbps-static descargado no coincide (sha256 {got}); no se usa.")
        if dest.exists():
            shutil.rmtree(dest)
        dest.mkdir(parents=True)
    r.run(["tar", "-xJf", str(tarball), "-C", str(dest)])
    if not r.dry_run:
        stamp.write_text(XBPS_STATIC + "\n")
        tarball.unlink(missing_ok=True)
    return xbps_bin(work)


def ensure_mklive(r: Runner, work: Path) -> Path:
    src = mklive_src(work)
    head = src / ".git" / "isobuilder-commit"
    if head.is_file() and head.read_text().strip() == MKLIVE_COMMIT and (src / "mklive.sh").is_file():
        r.emit("line", f"void-mklive ya está ({MKLIVE_COMMIT[:10]})")
        return src
    if src.exists() and not r.dry_run:
        shutil.rmtree(src)
    r.run(["git", "init", "-q", str(src)])
    r.run(["git", "-C", str(src), "fetch", "-q", "--depth", "1", MKLIVE_REPO, MKLIVE_COMMIT])
    r.run(["git", "-C", str(src), "checkout", "-q", "FETCH_HEAD"])
    if not r.dry_run:
        got = r.run(["git", "-C", str(src), "rev-parse", "HEAD"], capture=True).strip()
        if got != MKLIVE_COMMIT:
            raise BuildError(f"void-mklive no está en el commit esperado ({got})")
        head.write_text(MKLIVE_COMMIT + "\n")
    return src
