"""Construir una ISO de Void (lo llama core/build.py cuando el proyecto dice base = "void").

Los pasos son los mismos siete de Arch, con lo de Void: sin AUR ni PKGBUILD (tus programas
todavía no se empaquetan para Void), el repo local con xbps-create y la ISO con void-mklive.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Callable

import isoinstall
from isoinstall.backend.catalog import BUILTIN_FILE as DEFAULT_CATALOG

from ..project import Project
from ..runner import BuildError, Runner
from . import live, localrepo, tools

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

    step(3)
    repo_dir = localrepo.make_repo(r, xbps, work / "repo", packages)

    step(4)
    catalog_src = project.catalog_path() or DEFAULT_CATALOG
    include, live_pkgs, services = live.prepare_include(project, repo_dir, catalog_src, plasma_profile)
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
