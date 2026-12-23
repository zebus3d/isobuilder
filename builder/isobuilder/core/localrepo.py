"""Repo local de la distro: paquetes de AUR y propios, compilados con makepkg y unidos con repo-add.

La ISO lleva este repo dentro (/opt/<id>/repo) y el instalador lo usa con pacstrap, así que lo
que solo existe en AUR (Brave, drivers NVIDIA antiguos…) se instala igual que lo oficial.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from . import theme
from .project import Project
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


FLATHUB_APP = "https://flathub.org/api/v2/appstream/{}"
FLATPAK_ID = re.compile(r"^[A-Za-z][\w-]*(\.[A-Za-z0-9_-]+){2,}$")   # com.brave.Browser


def on_flathub(app_id: str, opener=urllib.request.urlopen) -> bool:
    """Si Flathub tiene esa app. Un id que no existe da 404; sin red, la excepción sube."""
    try:
        with opener(FLATHUB_APP.format(urllib.parse.quote(app_id)), timeout=30) as resp:
            return resp.status == 200
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return False
        raise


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
        runner.run_root([*helper, "install-deps", *plan.official_deps], reason=(
            "Para instalar con pacman lo que hace falta para compilar los paquetes de AUR: "
            + ", ".join(plan.official_deps) + "."))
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


# Con el formato «Nombre <correo>»: si no, makepkg avisa por la misma salida que --packagelist
# y el aviso se colaba en la lista (nunca había nada «ya compilado» y se recompilaba siempre).
PACKAGER = "isobuilder <isobuilder@localhost.invalid>"


def _packagelist(output: str) -> list[Path]:
    """Solo las rutas de los paquetes: makepkg mezcla avisos («==> ADVERTENCIA…») en la salida."""
    return [Path(l.strip()) for l in output.splitlines() if l.strip().startswith("/")]


def _makepkg(runner: Runner, src: Path, reuse: bool = True) -> list[Path]:
    env = {"PKGDEST": str(src / "pkgs"), "PACKAGER": PACKAGER}
    if runner.dry_run:
        runner.run(["makepkg", "-f", "--nodeps", "--noconfirm", "--nocheck"], cwd=src, env=env)
        return []
    expected = _packagelist(runner.run(["makepkg", "--packagelist"], cwd=src, env=env, capture=True))
    if reuse and expected and all(p.is_file() for p in expected):
        runner.emit("line", f"{src.name}: ya compilado, se reutiliza")
        return expected
    # --nodeps: las dependencias de ejecución no hacen falta para empaquetar; las de
    # compilación ya se instalaron con install-deps.
    runner.run(["makepkg", "-f", "--nodeps", "--noconfirm", "--nocheck", "--cleanbuild"],
               cwd=src, env=env)
    # Con pkgver() (recetas de git), makepkg acaba de reescribir la versión en el PKGBUILD: la
    # lista de antes puede ser de la versión vieja, así que se vuelve a pedir.
    built = _packagelist(runner.run(["makepkg", "--packagelist"], cwd=src, env=env, capture=True))
    return [p for p in built if p.is_file()]


def build_local_pkgbuild(runner: Runner, pkgdir: Path) -> list[Path]:
    """Compila un PKGBUILD propio (isoinstall, config de Plasma)."""
    return _makepkg(runner, pkgdir)


@dataclass
class OwnPackage:
    name: str
    description: str
    main: bool = True       # en una receta con varios paquetes, solo el primero; los demás son extras
    title: str = ""         # nombre para la gente («WPS Radar»), no el del paquete
    depends: list[str] = field(default_factory=list)   # solo los nombres, sin versión
    # Si sale marcado en el instalador. None: el principal de la receta sí y los extras no.
    default: bool | None = None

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
    # En .SRCINFO va primero la sección pkgbase (lo común) y luego una por paquete. Las
    # dependencias comunes se suman a las de cada paquete: para saber qué librerías propias
    # hacen falta basta con no quedarse corto.
    desc, pkgs, base_deps = "", [], []
    for line in out.splitlines():
        key, _, value = line.strip().partition(" = ")
        if key == "pkgdesc" and not pkgs:
            desc = value
        elif key == "pkgname":
            pkgs.append(OwnPackage(value, desc, main=not pkgs, depends=list(base_deps)))
        elif key == "pkgdesc" and pkgs:
            pkgs[-1].description = value
        elif key == "depends":
            (pkgs[-1].depends if pkgs else base_deps).append(dep_name(value))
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


# Lo que pasa de este tamaño no es parte de la receta, sino algo que descargó makepkg (una rueda
# de PyPI, un .zip de una release…).
RECIPE_FILE_MAX = 1 << 20


def recipe_hash(src: Path) -> str:
    """Huella de la receta original: el PKGBUILD y los ficheros pequeños que lo acompañan
    (.desktop, .install, parches). Solo el primer nivel, porque las recetas son planas: en las
    subcarpetas solo hay lo que deja makepkg si se compila a mano (src/, pkg/ y el clon de git,
    que cambia con cada fetch y haría recompilar siempre). Tampoco cuentan los paquetes ya hechos."""
    h = hashlib.sha256()
    for f in sorted(src.iterdir()):
        if (not f.is_file() or ".pkg.tar." in f.name or ".src.tar." in f.name
                or f.stat().st_size > RECIPE_FILE_MAX):
            continue
        h.update(f.name.encode() + b"\0" + f.read_bytes() + b"\0")
    return h.hexdigest()


def build_own_pkgbuild(runner: Runner, pkgdir: Path, src: Path | None = None) -> list[Path]:
    """Se reutiliza lo compilado si ni la receta ni el código han cambiado. Con pkgver() (recetas
    de git), «makepkg -od» solo trae los commits nuevos y recalcula la versión: si hay alguno, el
    nombre del paquete cambia y se compila. Si cambia la receta sin cambiar la versión, también."""
    # La huella de la receta con la que se compiló lo que hay en pkgs/ se guarda a su lado.
    stamp = pkgdir / "pkgs" / ".receta"
    digest = recipe_hash(src) if src else ""
    reuse = bool(digest) and stamp.is_file() and stamp.read_text() == digest
    if reuse and not runner.dry_run and "pkgver()" in (pkgdir / "PKGBUILD").read_text():
        # -o: solo descargar y extraer (y recalcular pkgver); -d: sin comprobar dependencias.
        # La integridad se comprueba igual si luego hay que compilar de verdad.
        runner.run(["makepkg", "-od", "--noprepare", "--noconfirm", "--skipinteg"], cwd=pkgdir,
                   env={"PACKAGER": PACKAGER})
    built = _makepkg(runner, pkgdir, reuse=reuse)
    if digest and built and not runner.dry_run:
        stamp.write_text(digest)
    return built


def is_program(pkg: OwnPackage) -> bool:
    return not pkg.name.startswith(LIBRARY_PREFIXES)


def is_library_recipe(pkgdir: Path) -> bool:
    """Por el nombre de la carpeta, sin ejecutar makepkg (la GUI lo usa al pintar la lista)."""
    return pkgdir.name.startswith(LIBRARY_PREFIXES)


_PKGDESC = re.compile(r"""^\s*pkgdesc=(["'])(.*?)\1""", re.M)


def recipe_summary(pkgdir: Path) -> tuple[str, str]:
    """Nombre visible y descripción de una receta leyendo el PKGBUILD como texto: es instantáneo,
    a diferencia de makepkg --printsrcinfo, y para enseñarlo en una lista basta."""
    text = (pkgdir / "PKGBUILD").read_text(errors="replace")
    m = _PKGDESC.search(text)
    title = _desktop_names(pkgdir).get(pkgdir.name) or pretty_name(pkgdir.name)
    return title, (m.group(2) if m else "")


def libraries_needed(chosen: list[list[OwnPackage]],
                     candidates: dict[Path, list[OwnPackage]]) -> list[Path]:
    """Recetas de librerías que hacen falta para las elegidas, también de forma indirecta
    (una librería que necesita otra). chosen: los paquetes de cada receta elegida;
    candidates: las librerías disponibles que no están elegidas, con sus paquetes."""
    wanted = {d for pkgs in chosen for p in pkgs for d in p.depends}
    added: list[Path] = []
    changed = True
    while changed:
        changed = False
        for path, pkgs in candidates.items():
            if path not in added and any(p.name in wanted for p in pkgs):
                added.append(path)
                wanted |= {d for p in pkgs for d in p.depends}
                changed = True
    return added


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


THEME_PKGBUILD = r'''pkgname={id}-theme
pkgver={version}
pkgrel=1
pkgdesc="Tema de Plasma de {name}"
arch=(any)
license=(custom)
depends=({depends})

package() {{
  cp -a "$startdir/tree/." "$pkgdir/"
}}
'''


def prepare_theme_pkg(work: Path, project: Project) -> Path:
    pkg = work / "pkg" / theme.package_name(project)
    theme.prepare_tree(project, pkg / "tree")
    (pkg / "PKGBUILD").write_text(THEME_PKGBUILD.format(
        id=project.id, name=project.name, version=time.strftime("%Y%m%d.%H%M"),
        depends=" ".join(theme.depends(project))))
    return pkg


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
