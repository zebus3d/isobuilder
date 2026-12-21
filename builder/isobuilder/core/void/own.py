"""Tus programas en una ISO de Void, sin xbps-src.

Cada receta de Arch (arch/<receta>/PKGBUILD) se compila con makepkg como en una ISO de Arch, y
lo que sale se reempaqueta con xbps-create: los mismos ficheros, con las dependencias de Void que
dice void/<receta>/void.toml. Las librerías que no están en Void salen de su rueda oficial de
PyPI (void/<nombre>/void.toml con «pypi»), comprobada por su sha256. Una receta sin void.toml
(mmd-viewer, compilado en Rust contra las librerías de Arch) no va en las ISOs de Void.

    [<paquete de Arch>]                    pypi = "PyJWT"
    name = "<nombre en Void>"   # opcional  version = "2.15.1"
    depends = ["python3", ...]              wheel = "pyjwt-2.15.1-py3-none-any.whl"
                                            sha256 = "…"
                                            depends = ["python3", ...]
"""

from __future__ import annotations

import hashlib
import shutil
import subprocess
import tomllib
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from ..project import is_private_recipe
from ..runner import BuildError, Runner
from . import localrepo

VOID_FILE = "void.toml"
VOID_REPO = "https://repo-default.voidlinux.org/current"
PYPI_FILES = "https://files.pythonhosted.org/packages/{tag}/{first}/{project}/{wheel}"
PKG_META = {".PKGINFO", ".BUILDINFO", ".MTREE", ".INSTALL", ".CHANGELOG"}


@dataclass
class VoidPkg:
    arch_name: str           # el paquete de Arch del que sale ("" si es una rueda de PyPI)
    name: str                # su nombre en Void
    depends: list[str] = field(default_factory=list)


@dataclass
class VoidRecipe:
    dir: Path
    packages: list[VoidPkg]
    arch_src: Path | None = None                  # la receta de arch/ que se reempaqueta
    wheel: dict | None = None                     # pypi, version, wheel, sha256

    @property
    def names(self) -> list[str]:
        return [p.name for p in self.packages]


def void_dir(arch_src: Path) -> Path | None:
    """arch/<receta> → void/<receta>, en la misma carpeta de recetas."""
    return arch_src.parent.parent / "void" / arch_src.name if arch_src.parent.name == "arch" else None


def _strings(value, where: str) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
        raise BuildError(f"{where}: «depends» tiene que ser una lista de nombres")
    return list(value)


def load_recipe(folder: Path, arch_src: Path | None = None) -> VoidRecipe:
    path = folder / VOID_FILE
    try:
        data = tomllib.loads(path.read_text())
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise BuildError(f"No se puede leer {path}: {exc}") from exc
    if "pypi" in data:
        for key in ("version", "wheel", "sha256"):
            if not isinstance(data.get(key), str) or not data[key]:
                raise BuildError(f"{path}: falta «{key}»")
        if not data["wheel"].endswith("-none-any.whl"):
            raise BuildError(f"{path}: solo valen ruedas de Python puro (…-none-any.whl)")
        pkg = VoidPkg("", folder.name, _strings(data.get("depends", []), str(path)))
        return VoidRecipe(folder, [pkg], wheel={k: data[k] for k in ("pypi", "version", "wheel", "sha256")})
    pkgs = []
    for arch_name, table in data.items():
        if not isinstance(table, dict):
            raise BuildError(f"{path}: «{arch_name}» tiene que ser una tabla [{arch_name}]")
        pkgs.append(VoidPkg(arch_name, table.get("name", arch_name),
                            _strings(table.get("depends", []), f"{path} [{arch_name}]")))
    if not pkgs:
        raise BuildError(f"{path} está vacío")
    return VoidRecipe(folder, pkgs, arch_src=arch_src)


def plan(chosen: list[Path]) -> tuple[list[VoidRecipe], list[Path]]:
    """Las recetas de Void de lo elegido y, detrás, las librerías de void/ que necesiten (de
    forma transitiva). Devuelve también las elegidas que no tienen versión para Void."""
    recipes: list[VoidRecipe] = []
    skipped: list[Path] = []
    folders: set[Path] = set()
    for src in chosen:
        vdir = void_dir(src)
        if vdir is None or not (vdir / VOID_FILE).is_file():
            skipped.append(src)
            continue
        recipes.append(load_recipe(vdir, src))
        folders.add(vdir.parent)
    # Todo lo que hay en void/ y se puede añadir solo, por nombre de Void.
    available: dict[str, VoidRecipe] = {}
    for folder in sorted(folders):
        for d in sorted(folder.iterdir()):
            if not (d / VOID_FILE).is_file() or is_private_recipe(d):
                continue
            arch_src = d.parent.parent / "arch" / d.name
            rec = load_recipe(d, arch_src if (arch_src / "PKGBUILD").is_file() else None)
            if rec.arch_src is None and rec.wheel is None:
                continue                 # una receta de Void sin su PKGBUILD no se puede hacer
            for n in rec.names:
                available.setdefault(n, rec)
    have = {n for r in recipes for n in r.names}
    queue = [d for r in recipes for p in r.packages for d in p.depends]
    while queue:
        dep = queue.pop(0)
        if dep in have or dep not in available:
            continue
        rec = available[dep]
        recipes.append(rec)
        have.update(rec.names)
        queue += [d for p in rec.packages for d in p.depends]
    return recipes, skipped


def void_python(r: Runner, xbps: Path) -> str:
    """La versión de Python de Void («3.14»): con ella están compilados los .pyc y las rutas de
    site-packages de los paquetes, así que tiene que ser la del Python de este equipo."""
    if r.dry_run:
        return host_python()
    out = r.run([str(xbps / "xbps-query"), "-M", "-i", f"--repository={VOID_REPO}", "-R",
                 "-p", "pkgver", "python3"], env=localrepo.ARCH_ENV, capture=True).strip()
    version = out.rpartition("-")[2].split("_")[0]           # python3-3.14.10_1 → 3.14.10
    return ".".join(version.split(".")[:2])


def host_python() -> str:
    out = subprocess.run(["python", "-c", "import sys; print('%d.%d' % sys.version_info[:2])"],
                         capture_output=True, text=True, check=False)
    return out.stdout.strip()


def pkg_file_version(path: Path, arch_name: str) -> tuple[str, str]:
    """name-pkgver-pkgrel-arch.pkg.tar.zst → (versión de xbps, arquitectura de xbps)."""
    stem = path.name.split(".pkg.tar.")[0]
    if not stem.startswith(arch_name + "-"):
        raise BuildError(f"{path.name} no es un paquete de {arch_name}")
    parts = stem[len(arch_name) + 1:].split("-")
    if len(parts) != 3:          # myprinter-ia-… no es de «myprinter»
        raise BuildError(f"{path.name} no es un paquete de {arch_name}")
    ver, rel, arch = parts
    ver = ver.replace(":", ".").replace("_", ".")
    rel = "".join(c for c in rel.split(".")[0] if c.isdigit()) or "1"
    return f"{ver}_{rel}", ("noarch" if arch == "any" else arch)


def _fresh(path: Path) -> Path:
    if path.exists():
        shutil.rmtree(path)
    path.mkdir(parents=True)
    return path


def _create(r: Runner, xbps: Path, tree: Path, out_dir: Path, pkgver: str, arch: str,
            desc: str, depends: list[str]) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    cmd = [str(xbps / "xbps-create"), "-q", "-A", arch, "-n", pkgver, "-s", desc[:80] or pkgver]
    if depends:
        cmd += ["-D", " ".join(f"{d}>=0" for d in depends)]
    r.run([*cmd, str(tree)], cwd=out_dir, env=localrepo.ARCH_ENV)
    return out_dir / f"{pkgver}.{arch}.xbps"


def repackage(r: Runner, xbps: Path, work: Path, built: list[Path], recipe: VoidRecipe,
              descriptions: dict[str, str], out_dir: Path) -> list[Path]:
    """Los paquetes de Arch de una receta, como paquetes de xbps con los nombres y dependencias
    de Void."""
    files = {}
    for f in built:
        for p in recipe.packages:
            try:
                pkg_file_version(f, p.arch_name)
            except BuildError:
                continue
            files[p.arch_name] = f
    out = []
    for p in recipe.packages:
        f = files.get(p.arch_name)
        if f is None:
            if r.dry_run:
                r.emit("line", f"{p.name}: se reempaquetaría {p.arch_name} con xbps-create")
                continue
            raise BuildError(f"makepkg no ha dado el paquete {p.arch_name} (mira {recipe.dir}/{VOID_FILE})")
        version, arch = pkg_file_version(f, p.arch_name)
        tree = _fresh(work / "void" / "pkg" / p.name)
        r.run(["tar", "--zstd", "-xpf", str(f), "-C", str(tree)])
        for meta in PKG_META:
            (tree / meta).unlink(missing_ok=True)
        out.append(_create(r, xbps, tree, out_dir, f"{p.name}-{version}", arch,
                           descriptions.get(p.arch_name, ""), p.depends))
    return out


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def wheel_url(w: dict) -> str:
    """La URL estable de PyPI: /packages/<etiqueta de Python>/<inicial>/<proyecto>/<rueda>."""
    project = w["pypi"]
    tag = w["wheel"][:-len(".whl")].split("-")[-3]          # py3, py2.py3…
    return PYPI_FILES.format(tag=tag, first=project[0], project=project, wheel=w["wheel"])


def extract_wheel(wheel: Path, tree: Path, python: str) -> None:
    """Una rueda de Python puro, en el site-packages de Void. Lo de <dist>.data/purelib va al
    mismo sitio; los scripts de .data no hacen falta para usarla como librería."""
    site = tree / "usr" / "lib" / f"python{python}" / "site-packages"
    with zipfile.ZipFile(wheel) as zf:
        for info in zf.infolist():
            name = info.filename
            parts = Path(name).parts
            if info.is_dir() or not parts or name.startswith("/") or ".." in parts:
                continue
            if parts[0].endswith(".data"):
                if len(parts) < 3 or parts[1] not in ("purelib", "platlib"):
                    continue
                parts = parts[2:]
            dest = site.joinpath(*parts)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(zf.read(info))
            dest.chmod(0o644)


def build_wheel(r: Runner, xbps: Path, work: Path, recipe: VoidRecipe, python: str,
                out_dir: Path) -> Path | None:
    w = recipe.wheel
    cache = work / "void" / "wheels"
    cache.mkdir(parents=True, exist_ok=True)
    wheel = cache / w["wheel"]
    if not (wheel.is_file() and _sha256(wheel) == w["sha256"]):
        r.run(["curl", "-fsSL", "--retry", "3", "-o", str(wheel), wheel_url(w)])
        if r.dry_run:
            return None
        got = _sha256(wheel)
        if got != w["sha256"]:
            wheel.unlink(missing_ok=True)
            raise BuildError(f"La rueda {w['wheel']} no coincide con su sha256 ({got}); no se usa.")
    pkg = recipe.packages[0]
    tree = _fresh(work / "void" / "pkg" / pkg.name)
    extract_wheel(wheel, tree, python)
    version = w["version"].replace("-", ".").replace("_", ".")
    return _create(r, xbps, tree, out_dir, f"{pkg.name}-{version}_1", "noarch",
                   f"{w['pypi']} (librería de Python, de PyPI)", pkg.depends)
