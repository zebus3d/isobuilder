"""Orquesta la construcción completa de una ISO. Emite eventos para la CLI y la GUI."""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import isoinstall
from isoinstall.backend.catalog import BUILTIN_FILE as DEFAULT_CATALOG, load_catalog
from isoinstall.backend.drivers import NVIDIA_AUR_PACKAGES
from isoinstall.backend.plan import AUR_HELPER

from . import localrepo
from .profile import RELENG, generate_profile
from .project import Project
from .runner import BuildError, Runner

ROOT_HELPER = Path(__file__).resolve().parent.parent / "root_helper.py"
REQUIRED_TOOLS = {"mkarchiso": "archiso", "makepkg": "pacman", "repo-add": "pacman", "git": "git"}


MKARCHISO_REASON = (
    "Para crear la ISO: mkarchiso instala el sistema de la ISO en una carpeta aparte (como un "
    "chroot) con pacman, monta /proc y /dev dentro y deja los ficheros con dueño root. Solo eso "
    "va como administrador; al acabar, la ISO pasa a ser tuya.")

STEPS = ["Comprobar", "Paquetes de AUR", "Paquetes propios", "Repo local",
         "Perfil de archiso", "Construir la ISO", "Suma de comprobación"]


@dataclass
class BuildOptions:
    dry_run: bool = False
    skip_aur: bool = False          # para iterar rápido: sin AUR (sin Brave, sin NVIDIA antiguos)
    skip_iso: bool = False          # todo menos mkarchiso
    fast_compression: bool = False  # zstd-3 en vez de xz: ~30× más rápido comprimiendo, ISO algo mayor


def helper_cmd() -> list[str]:
    return [sys.executable if Path(sys.executable).is_file() else "/usr/bin/python3", "-I",
            str(ROOT_HELPER)]


def aur_wanted(project: Project) -> list[str]:
    catalog = load_catalog(project.catalog_path() or DEFAULT_CATALOG)
    names = project.aur_packages + catalog.aur_packages()
    if project.nvidia_legacy:
        names += NVIDIA_AUR_PACKAGES
    if names:   # si se instala algo de AUR, que se pueda actualizar (con yay)
        names.append(AUR_HELPER)
    return list(dict.fromkeys(names))


def steps_for(base: str) -> list[str]:
    if base == "void":
        from .void.build import STEPS as VOID_STEPS
        return VOID_STEPS
    return STEPS


def check_environment(base: str = "arch") -> list[str]:
    if base == "void":
        from .void.build import check_environment as void_check
        return void_check()
    problems = [f"Falta {tool} (instala el paquete «{pkg}»)"
                for tool, pkg in REQUIRED_TOOLS.items() if shutil.which(tool) is None]
    if not RELENG.is_dir():
        problems.append(f"No existe {RELENG} (instala «archiso»)")
    return problems


def build(project: Project, on_event: Callable | None = None, opts: BuildOptions | None = None,
          runner: Runner | None = None) -> Path | None:
    opts = opts or BuildOptions()
    log = project.work_dir / "build.log"
    if log.exists():
        log.unlink()
    r = runner or Runner(on_event, dry_run=opts.dry_run, log_path=log)
    if project.is_void:
        from .void.build import build as build_void
        return build_void(project, r, opts, helper_cmd(), isoinstall_version, sha256)
    steps = STEPS
    total = len(steps)

    def step(i: int) -> None:
        r.emit("step", steps[i], i, total)

    work = project.work_dir
    work.mkdir(parents=True, exist_ok=True)

    step(0)
    problems = check_environment()
    if problems and not opts.dry_run:
        raise BuildError("\n".join(problems))
    for p in problems:
        r.emit("line", f"aviso: {p}")

    step(1)
    packages: list[Path] = []
    if opts.skip_aur:
        r.emit("line", "Se omite AUR (--skip-aur).")
    else:
        names = aur_wanted(project)
        r.emit("line", "AUR: " + ", ".join(names))
        plan = localrepo.resolve_aur(names)
        if plan.official_deps:
            r.emit("line", "Dependencias para compilar: " + ", ".join(plan.official_deps))
        packages += localrepo.build_aur(r, plan, work, helper_cmd())

    step(2)
    version = isoinstall_version()
    pkg = localrepo.prepare_isoinstall_pkg(work, Path(isoinstall.__file__).parent, version, project.name)
    packages += localrepo.build_local_pkgbuild(r, pkg)
    if project.has_theme:
        r.emit("line", f"Tema de Plasma de {project.name}")
        packages += localrepo.build_local_pkgbuild(r, localrepo.prepare_theme_pkg(work, project))
    plasma_profile = False
    if project.plasma_capture:
        if (project.plasma_dir / "skel").is_dir():
            pkg = localrepo.prepare_plasma_pkg(work, project.plasma_dir, project.id, project.name)
            packages += localrepo.build_local_pkgbuild(r, pkg)
            plasma_profile = True
        else:
            r.emit("line", "aviso: no hay Plasma capturado; ejecuta «isobuilder capture-plasma». "
                           "Se usará el Plasma de serie.")
    own_programs: list[localrepo.OwnPackage] = []
    chosen = project.own_pkgbuild_dirs()
    recipes = {src: _srcinfo(src) for src in chosen}
    # Las librerías de la carpeta de recetas (python-claude-agent-sdk…) no se eligen: entran
    # solas si algún programa elegido las necesita.
    libs = {d: _srcinfo(d) for d in project.own_folder_recipes()
            if d not in recipes and localrepo.is_library_recipe(d)}
    for lib in localrepo.libraries_needed(list(recipes.values()), libs):
        r.emit("line", f"Librería que necesitan tus programas: {lib.name}")
        recipes[lib] = libs[lib]
    not_default = set(project.own_not_default_dirs())
    for src, pkgs in recipes.items():
        r.emit("line", f"Programa propio: {src}")
        for p in pkgs:
            if src in not_default:
                p.default = False       # en la ISO, pero el instalador lo ofrece sin marcar
        own_programs += [p for p in pkgs if localrepo.is_program(p)]
        packages += localrepo.build_own_pkgbuild(r, localrepo.prepare_own_pkg(work, src), src)

    step(3)
    repo_dir = work / "repo"
    localrepo.make_repo(r, repo_dir, project.id, packages)

    step(4)
    if RELENG.is_dir():
        profile = generate_profile(project, repo_dir, catalog_src=project.catalog_path() or DEFAULT_CATALOG,
                                   plasma_profile=plasma_profile, own_programs=own_programs,
                                   fast_compression=opts.fast_compression, skip_aur=opts.skip_aur)
        r.emit("line", f"Perfil generado en {profile}")
    else:
        r.emit("line", "aviso: sin archiso no se puede generar el perfil")

    step(5)
    if opts.skip_iso:
        r.emit("line", "Se omite mkarchiso (--skip-iso).")
        return None
    r.run_root([*helper_cmd(), "mkarchiso", str(work), str(project.out_dir),
                str(os.getuid()), str(os.getgid())], reason=MKARCHISO_REASON)

    step(6)
    if opts.dry_run:
        r.emit("done", "Simulación terminada")
        return None
    isos = sorted(project.out_dir.glob(f"{project.id}-*.iso"), key=lambda p: p.stat().st_mtime)
    if not isos:
        raise BuildError("mkarchiso no ha generado ninguna ISO")
    iso = isos[-1]
    digest = sha256(iso)
    (iso.parent / (iso.name + ".sha256")).write_text(f"{digest}  {iso.name}\n")
    r.emit("done", f"{iso}  ({iso.stat().st_size / 1024**3:.2f} GiB)")
    return iso


def _srcinfo(src: Path) -> list[localrepo.OwnPackage]:
    try:
        return localrepo.srcinfo(src)
    except (OSError, subprocess.CalledProcessError) as exc:
        raise BuildError(f"El PKGBUILD de {src} tiene un error: {exc}") from exc


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def isoinstall_version() -> str:
    try:
        from importlib.metadata import version
        return version("isobuilder")
    except Exception:  # noqa: BLE001
        return "0.1.0"
