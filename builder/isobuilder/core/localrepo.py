"""Repo local de la distro: paquetes de AUR y propios, compilados con makepkg y unidos con repo-add.

La ISO lleva este repo dentro (/opt/<id>/repo) y el instalador lo usa con pacstrap, así que lo
que solo existe en AUR (Brave, drivers NVIDIA antiguos…) se instala igual que lo oficial.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from .runner import BuildError, Runner

AUR_RPC = "https://aur.archlinux.org/rpc/v5/info"
AUR_GIT = "https://aur.archlinux.org/{}.git"
DEP_NAME = re.compile(r"^([^<>=:]+)")


@dataclass
class AurPackage:
    name: str
    base: str
    version: str
    depends: list[str] = field(default_factory=list)
    makedepends: list[str] = field(default_factory=list)


def dep_name(dep: str) -> str:
    m = DEP_NAME.match(dep.strip())
    return m.group(1) if m else dep


def aur_info(names: list[str], opener=urllib.request.urlopen) -> dict[str, AurPackage]:
    if not names:
        return {}
    query = urllib.parse.urlencode([("arg[]", n) for n in names])
    with opener(f"{AUR_RPC}?{query}", timeout=30) as resp:
        data = json.load(resp)
    if data.get("type") == "error":
        raise BuildError(f"AUR: {data.get('error')}")
    return {r["Name"]: AurPackage(r["Name"], r["PackageBase"], r["Version"],
                                  [dep_name(d) for d in r.get("Depends", [])],
                                  [dep_name(d) for d in r.get("MakeDepends", [])])
            for r in data.get("results", [])}


def in_official_repos(name: str) -> bool:
    """Sirve también para nombres virtuales (provides): pacman los resuelve."""
    r = subprocess.run(["pacman", "-Sp", "--print-format", "%n", name], capture_output=True)
    return r.returncode == 0


@dataclass
class AurPlan:
    packages: dict[str, AurPackage]                     # todo lo de AUR, incluidas dependencias
    bases: list[str]                                    # pkgbase en orden de compilación
    official_deps: list[str]                            # lo que hay que instalar para compilar


def resolve_aur(names: list[str], info=aur_info, official=in_official_repos) -> AurPlan:
    """Busca los paquetes y sus dependencias de AUR, y ordena las compilaciones."""
    found: dict[str, AurPackage] = {}
    official_deps: set[str] = set()
    pending = list(dict.fromkeys(names))
    while pending:
        batch = [n for n in pending if n not in found]
        pending = []
        if not batch:
            break
        res = info(batch)
        missing = [n for n in batch if n not in res]
        if missing:
            raise BuildError(f"No están en AUR: {', '.join(missing)}")
        found.update(res)
        for pkg in res.values():
            for dep in pkg.depends + pkg.makedepends:
                if dep in found or dep in official_deps:
                    continue
                if official(dep):
                    if dep in pkg.makedepends:
                        official_deps.add(dep)
                else:
                    pending.append(dep)
    # Orden: un pkgbase va después de los pkgbase de sus dependencias de AUR.
    order: list[str] = []
    visiting: set[str] = set()

    def visit(name: str) -> None:
        base = found[name].base
        if base in order:
            return
        if name in visiting:
            raise BuildError(f"Dependencia circular en AUR: {name}")
        visiting.add(name)
        for dep in found[name].depends + found[name].makedepends:
            if dep in found:
                visit(dep)
        visiting.discard(name)
        if base not in order:
            order.append(base)

    for n in found:
        visit(n)
    aur_make = [d for p in found.values() for d in p.makedepends if d in found]
    if aur_make:
        raise BuildError("Paquetes de AUR que necesitan otros de AUR solo para compilar "
                         f"(no soportado todavía): {', '.join(sorted(set(aur_make)))}")
    return AurPlan(found, order, sorted(official_deps))


# --- compilar ----------------------------------------------------------------------------------


def build_aur(runner: Runner, plan: AurPlan, work: Path, helper: list[str]) -> list[Path]:
    """Clona/actualiza cada pkgbase y lo compila si no está ya compilado. Devuelve los .pkg."""
    if plan.official_deps:
        runner.run_root([*helper, "install-deps", *plan.official_deps])
    built: list[Path] = []
    aur_dir = work / "aur"
    aur_dir.mkdir(parents=True, exist_ok=True)
    for base in plan.bases:
        src = aur_dir / base
        if (src / ".git").is_dir():
            runner.run(["git", "-C", str(src), "pull", "--ff-only", "-q"])
        else:
            runner.run(["git", "clone", "-q", "--depth", "1", AUR_GIT.format(base), str(src)])
        built += _makepkg(runner, src)
    return built


def _makepkg(runner: Runner, src: Path, reuse: bool = True) -> list[Path]:
    env = {"PKGDEST": str(src / "pkgs"), "PACKAGER": "isobuilder"}
    if runner.dry_run:
        runner.run(["makepkg", "-f", "--nodeps", "--noconfirm", "--nocheck"], cwd=src, env=env)
        return []
    expected = [Path(p) for p in runner.run(["makepkg", "--packagelist"], cwd=src, env=env,
                                            capture=True).split()]
    if reuse and expected and all(p.is_file() for p in expected):
        runner.emit("line", f"{src.name}: ya compilado, se reutiliza")
        return expected
    # --nodeps: las dependencias de ejecución no hacen falta para empaquetar; las de
    # compilación ya se instalaron con install-deps.
    runner.run(["makepkg", "-f", "--nodeps", "--noconfirm", "--nocheck", "--cleanbuild"],
               cwd=src, env=env)
    return [p for p in expected if p.is_file()]


def build_local_pkgbuild(runner: Runner, pkgdir: Path) -> list[Path]:
    """Compila un PKGBUILD propio (isoinstall, config de Plasma)."""
    return _makepkg(runner, pkgdir)


@dataclass
class OwnPackage:
    name: str
    description: str
    main: bool = True       # en una receta con varios paquetes, solo el primero; los demás son extras
    title: str = ""         # nombre para la gente («WPS Radar»), no el del paquete

    def __post_init__(self) -> None:
        self.title = self.title or pretty_name(self.name)


def pretty_name(pkg: str) -> str:
    """«dolphin-video-tools» → «Dolphin Video Tools»; las siglas cortas, en mayúsculas («MMD»)."""
    return " ".join(w.upper() if len(w) <= 3 else w.capitalize() for w in pkg.split("-"))


def _desktop_names(pkgdir: Path) -> dict[str, str]:
    """El Name= de los .desktop que acompañan a la receta, por nombre de fichero (butaca → Butaca)."""
    names = {}
    for f in pkgdir.glob("*.desktop"):
        for line in f.read_text(errors="replace").splitlines():
            if line.startswith("Name="):
                names[f.stem] = line[5:].strip()
                break
    return names


# Lo que empieza así es una dependencia de otro programa, no algo que el usuario elija.
LIBRARY_PREFIXES = ("python-", "lib", "perl-", "ruby-", "nodejs-", "rust-", "go-")


def srcinfo(pkgdir: Path) -> list[OwnPackage]:
    """Nombres y descripciones de un PKGBUILD (makepkg --printsrcinfo, sin compilar nada)."""
    out = subprocess.run(["makepkg", "--printsrcinfo"], cwd=pkgdir, capture_output=True,
                         text=True, check=True).stdout
    desc, pkgs = "", []
    for line in out.splitlines():
        key, _, value = line.strip().partition(" = ")
        if key == "pkgdesc" and not pkgs:
            desc = value
        elif key == "pkgname":
            pkgs.append(OwnPackage(value, desc, main=not pkgs))
        elif key == "pkgdesc" and pkgs:
            pkgs[-1].description = value
    # Nombre visible: el del .desktop si lo hay; un extra (myprinter-ia) lleva el del principal
    # delante («MyPrinter IA»).
    names = _desktop_names(pkgdir)
    for p in pkgs:
        if p.name in names:
            p.title = names[p.name]
        elif not p.main and pkgs[0].name in names and p.name.startswith(pkgs[0].name + "-"):
            rest = p.name[len(pkgs[0].name) + 1:]
            p.title = f"{names[pkgs[0].name]} {pretty_name(rest)}"
    return pkgs


def prepare_own_pkg(work: Path, src: Path) -> Path:
    """Copia el PKGBUILD a work/own/<carpeta>: makepkg reescribe pkgver y deja sus fuentes al
    lado, y así la carpeta original no se toca. Las fuentes clonadas se reutilizan entre builds."""
    dest = work / "own" / src.name
    ignore = shutil.ignore_patterns("src", "pkg", "*.pkg.tar.*", ".git")
    shutil.copytree(src, dest, dirs_exist_ok=True, ignore=ignore)
    return dest


def build_own_pkgbuild(runner: Runner, pkgdir: Path) -> list[Path]:
    """Siempre se recompila: un PKGBUILD de git no sabe si hay commits nuevos hasta construirlo."""
    return _makepkg(runner, pkgdir, reuse=False)


def is_program(pkg: OwnPackage) -> bool:
    return not pkg.name.startswith(LIBRARY_PREFIXES)


def make_repo(runner: Runner, repo_dir: Path, repo_name: str, packages: list[Path]) -> Path:
    if repo_dir.exists():
        shutil.rmtree(repo_dir)
    repo_dir.mkdir(parents=True)
    copies = []
    for p in packages:
        dest = repo_dir / p.name
        if not runner.dry_run:
            shutil.copy2(p, dest)
        copies.append(str(dest))
    db = repo_dir / f"{repo_name}.db.tar.zst"
    if copies:
        runner.run(["repo-add", "-q", str(db), *copies])
    elif not runner.dry_run:
        # Repo vacío pero válido: pacman no falla al leerlo.
        runner.run(["repo-add", "-q", str(db)])
    return db


# --- PKGBUILDs propios ---------------------------------------------------------------------------

ISOINSTALL_PKGBUILD = r'''pkgname=isoinstall
pkgver={version}
pkgrel=1
pkgdesc="Instalador en terminal (Textual) de {name}"
arch=(any)
license=(GPL-3.0-or-later)
depends=(python python-textual arch-install-scripts gptfdisk btrfs-progs dosfstools e2fsprogs
         xfsprogs util-linux pciutils iwd reflector parted)

package() {{
  install -d "$pkgdir/usr/lib/isoinstall"
  cp -r "$startdir/isoinstall" "$pkgdir/usr/lib/isoinstall/"
  find "$pkgdir" -name __pycache__ -prune -exec rm -rf {{}} +
  install -d "$pkgdir/usr/bin"
  cat > "$pkgdir/usr/bin/isoinstall" <<'EOF'
#!/bin/sh
exec python3 -I -c 'import sys; sys.path.insert(0, "/usr/lib/isoinstall"); from isoinstall.app import main; sys.exit(main())' "$@"
EOF
  chmod 755 "$pkgdir/usr/bin/isoinstall"
}}
'''

PLASMA_PKGBUILD = r'''pkgname={id}-plasma-config
pkgver={version}
pkgrel=1
pkgdesc="Configuración de Plasma de {name} (para usuarios nuevos)"
arch=(any)
license=(custom)
depends=(plasma-desktop)

package() {{
  if [ -d "$startdir/skel" ]; then
    install -d "$pkgdir/etc/skel"
    cp -a "$startdir/skel/." "$pkgdir/etc/skel/"
  fi
  if [ -d "$startdir/assets" ]; then
    install -d "$pkgdir/usr/share/{id}"
    cp -a "$startdir/assets/." "$pkgdir/usr/share/{id}/"
  fi
  if [ -d "$startdir/xdg" ]; then
    install -d "$pkgdir/etc/xdg"
    cp -a "$startdir/xdg/." "$pkgdir/etc/xdg/"
  fi
}}
'''


def prepare_isoinstall_pkg(work: Path, installer_src: Path, version: str, name: str) -> Path:
    pkg = work / "pkg" / "isoinstall"
    if pkg.exists():
        shutil.rmtree(pkg)
    pkg.mkdir(parents=True)
    shutil.copytree(installer_src, pkg / "isoinstall",
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    (pkg / "PKGBUILD").write_text(ISOINSTALL_PKGBUILD.format(version=version, name=name))
    return pkg


def prepare_plasma_pkg(work: Path, captured: Path, distro_id: str, name: str) -> Path:
    pkg = work / "pkg" / f"{distro_id}-plasma-config"
    if pkg.exists():
        shutil.rmtree(pkg)
    shutil.copytree(captured, pkg, symlinks=True)
    version = time.strftime("%Y%m%d.%H%M")
    (pkg / "PKGBUILD").write_text(PLASMA_PKGBUILD.format(id=distro_id, version=version, name=name))
    return pkg
