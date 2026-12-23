"""Construir una ISO de Void (lo llama core/build.py cuando el proyecto dice base = "void").

Los pasos son los mismos siete de Arch, con lo de Void: sin AUR, tus programas reempaquetados
para xbps (ver own.py), el repo local con xbps-create y la ISO con void-mklive.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from typing import Callable

import isoinstall
from isoinstall.backend.catalog import BUILTIN_FILE as DEFAULT_CATALOG

from .. import localrepo as arch_repo, theme
from ..project import Project
from ..runner import BuildError, Runner
from . import live, localrepo, own, tools

STEPS = ["Comprobar", "Herramientas de Void", "Paquetes propios", "Repo local",
         "Entorno live", "Construir la ISO", "Suma de comprobación"]

MKLIVE_REASON = (
    "Para crear la ISO: void-mklive instala el sistema de la ISO en una carpeta aparte (como un "
    "chroot) con xbps, monta /proc, /dev y una imagen de disco, y deja los ficheros con dueño "
    "root. Solo eso va como administrador; al acabar, la ISO pasa a ser tuya.")


def check_environment() -> list[str]:
    return tools.check_host()


def build(project: Project, r: Runner, opts, helper_cmd: list[str],
          isoinstall_version: Callable[[], str], sha256: Callable[[Path], str]) -> Path | None:
    total = len(STEPS)

    def step(i: int) -> None:
        r.emit("step", STEPS[i], i, total)

    work = project.work_dir
    work.mkdir(parents=True, exist_ok=True)

    step(0)
    problems = check_environment()
    if problems and not opts.dry_run:
        raise BuildError("\n".join(problems))
    for p in problems:
        r.emit("line", f"aviso: {p}")
    for ignored in project.ignored_for_base():
        r.emit("line", f"aviso: en Void se ignora {ignored}")

    step(1)
    xbps = tools.ensure_xbps(r, work)
    mklive_src = tools.ensure_mklive(r, work)

    step(2)
    pkg_dir = work / "void" / "packages"
    version = localrepo.pkg_version(isoinstall_version())
    tree = localrepo.prepare_isoinstall_tree(work, Path(isoinstall.__file__).parent)
    packages = [localrepo.create_package(r, xbps, tree, pkg_dir, "isoinstall", version,
                                         f"Instalador en terminal (Textual) de {project.name}",
                                         localrepo.ISOINSTALL_DEPENDS)]
    if project.has_theme:
        name = theme.package_name(project)
        tree = theme.prepare_tree(project, work / "void" / "pkg" / name)
        packages.append(localrepo.create_package(r, xbps, tree, pkg_dir, name, version,
                                                 f"Tema de Plasma de {project.name}", theme.depends(project)))
    plasma_profile = False
    if project.plasma_capture:
        if (project.plasma_dir / "skel").is_dir():
            tree = localrepo.prepare_plasma_tree(work, project.plasma_dir, project.id)
            packages.append(localrepo.create_package(
                r, xbps, tree, pkg_dir, f"{project.id}-plasma-config", version,
                f"Configuración de Plasma de {project.name} (para usuarios nuevos)",
                ["plasma-desktop"]))
            plasma_profile = True
        else:
            r.emit("line", "aviso: no hay Plasma capturado; ejecuta «isobuilder capture-plasma». "
                           "Se usará el Plasma de serie.")

    own_pkgs, own_programs = _own_programs(project, r, xbps, work, pkg_dir)
    packages += own_pkgs

    step(3)
    repo_dir = localrepo.make_repo(r, xbps, work / "repo", packages)

    step(4)
    catalog_src = project.catalog_path() or DEFAULT_CATALOG
    include, live_pkgs, services = live.prepare_include(project, repo_dir, catalog_src, plasma_profile,
                                                        own_programs)
    script_dir = work / "void" / "mklive"
    if (mklive_src / "mklive.sh").is_file():
        live.prepare_mklive(mklive_src, script_dir, project.live_desktop, project.name)
    elif not opts.dry_run:
        raise BuildError(f"No está void-mklive en {mklive_src}")
    project.out_dir.mkdir(parents=True, exist_ok=True)
    output = project.out_dir / f"{project.id}-{project.iso_version}-x86_64.iso"
    args = live.mklive_args(project, include, repo_dir, live_pkgs, services, output,
                            tools.tools_dir(work) / "xbps-cache", opts.fast_compression)
    live.write_mklive_job(work, args, project.live_desktop)
    r.emit("line", f"Entorno live en {include}; void-mklive en {script_dir}")
    r.emit("line", "Paquetes del live: " + " ".join(live_pkgs))

    step(5)
    if not opts.skip_iso:
        _prefetch(r, xbps, work, repo_dir, args[args.index("-p") + 1].split())   # con lo que añade --fast
    if opts.skip_iso:
        r.emit("line", "Se omite void-mklive (--skip-iso).")
        return None
    if output.exists() and not opts.dry_run:
        output.unlink()
    r.run_root([*helper_cmd, "mklive", str(work), str(project.out_dir),
                str(os.getuid()), str(os.getgid())], reason=MKLIVE_REASON)

    step(6)
    if opts.dry_run:
        r.emit("done", "Simulación terminada")
        return None
    if not output.is_file():
        raise BuildError("void-mklive no ha generado la ISO")
    digest = sha256(output)
    (output.parent / (output.name + ".sha256")).write_text(f"{digest}  {output.name}\n")
    r.emit("done", f"{output}  ({output.stat().st_size / 1024**3:.2f} GiB)")
    return output


# Lo que mklive.sh añade por su cuenta a -p (PACKAGE_LIST, el sistema base, el kernel e
# INITRAMFS_PKGS): también se baja antes.
FASTLY = "https://repo-fastly.voidlinux.org"
MKLIVE_EXTRA = ["jq", "base-system", "linux", "linux-base", "binutils", "xz", "device-mapper",
                "dhclient", "dracut-network", "openresolv"]


def _prefetch(r: Runner, xbps: Path, work: Path, repo_dir: Path, live_pkgs: list[str]) -> None:
    """xbps (dentro de mklive) baja los paquetes de uno en uno; antes se bajan aquí, varios a la
    vez y sin root, a su misma caché. Si falla, mklive baja lo que falte."""
    root = work / "void" / "prefetch-root"
    keys = tools.tools_dir(work) / "xbps" / "var" / "db" / "xbps" / "keys"
    if not r.dry_run:
        (root / "var/db/xbps").mkdir(parents=True, exist_ok=True)
        if keys.is_dir():
            shutil.copytree(keys, root / "var/db/xbps/keys", dirs_exist_ok=True)
    # El índice, de Fastly (no de repo-default: responde 429 a las descargas en paralelo); los
    # paquetes, de los mirrors más rápidos desde este equipo (--measure; solo se mide si hay
    # bastante que bajar). Los ficheros son los mismos en todos los mirrors.
    repos = [str(repo_dir), f"{FASTLY}/current", f"{FASTLY}/current/nonfree"]
    r.run([sys.executable, "-m", "isoinstall.backend.void_prefetch", "--xbps", str(xbps / "xbps-install"),
           "--root", str(root), "--cache", str(tools.tools_dir(work) / "xbps-cache"),
           *[a for repo in repos for a in ("-R", repo)], "--measure", "--",
           *dict.fromkeys([*live_pkgs, *MKLIVE_EXTRA])], env=localrepo.ARCH_ENV, check=False)


def _own_programs(project: Project, r: Runner, xbps: Path, work: Path,
                  pkg_dir: Path) -> tuple[list[Path], list[arch_repo.OwnPackage]]:
    """Tus programas, compilados con makepkg y reempaquetados para xbps (ver own.py). Devuelve
    los paquetes y los programas que ofrece el instalador (con sus nombres de Void)."""
    chosen = project.own_pkgbuild_dirs()
    if not chosen:
        return [], []
    recipes, skipped = own.plan(chosen)
    for src in skipped:
        r.emit("line", f"aviso: {src.name} no tiene versión para Void (falta void/{src.name}/"
                       f"{own.VOID_FILE} en la carpeta de recetas); no va en la ISO")
    if not recipes:
        return [], []
    compiled = [rec for rec in recipes if rec.arch_src and not rec.container]
    if any(rec.arch_src for rec in recipes) and shutil.which("makepkg") is None and not r.dry_run:
        raise BuildError("Para meter tus programas en una ISO de Void hace falta makepkg (pacman): "
                         "se compilan con su receta de Arch y se reempaquetan para Void.")
    python = own.void_python(r, xbps)
    if compiled and python != own.host_python():
        raise BuildError(f"Void tiene Python {python} y este equipo {own.host_python()}: tus programas "
                         "se compilan con el Python de este equipo, así que no funcionarían en Void.")
    not_default = set(project.own_not_default_dirs())
    image_deps = sorted({d for rec in recipes if rec.container for d in rec.makedepends})
    packages: list[Path] = []
    programs: list[arch_repo.OwnPackage] = []
    for rec in recipes:
        if rec.wheel:
            r.emit("line", f"Librería de PyPI para Void: {rec.names[0]} {rec.wheel['version']}")
            pkg = own.build_wheel(r, xbps, work, rec, python, pkg_dir)
            packages += [pkg] if pkg else []
            continue
        r.emit("line", f"Programa propio para Void: {rec.arch_src}")
        try:
            info = arch_repo.srcinfo(rec.arch_src)
        except (OSError, subprocess.CalledProcessError) as exc:
            raise BuildError(f"El PKGBUILD de {rec.arch_src} tiene un error: {exc}") from exc
        descriptions = {i.name: i.description for i in info}
        if rec.container:
            r.emit("line", f"{rec.arch_src.name}: se compila dentro de Void (podman), contra sus librerías")
            packages += own.build_in_void(r, xbps, work, rec, arch_repo.prepare_own_pkg(work, rec.arch_src),
                                          descriptions, pkg_dir, image_deps)
        else:
            built = arch_repo.build_own_pkgbuild(r, arch_repo.prepare_own_pkg(work, rec.arch_src),
                                                 rec.arch_src)
            packages += own.repackage(r, xbps, work, built, rec, descriptions, pkg_dir)
        if rec.arch_src not in chosen:
            continue                       # una librería que entra porque la necesita otro
        names = {p.arch_name: p.name for p in rec.packages}
        for i in info:
            if i.name in names and arch_repo.is_program(i):
                programs.append(replace(i, name=names[i.name],
                                        default=False if rec.arch_src in not_default else i.default))
    return packages, programs
