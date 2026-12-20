"""isobuilder: crea ISOs de Arch Linux o de Void Linux con instalador propio.

  isobuilder new DIR [--base void]    crea un proyecto de ejemplo (Arch, o Void)
  isobuilder capture-plasma PROYECTO  copia tu Plasma (para el perfil «Mi Plasma»)
  isobuilder build PROYECTO           genera la ISO
  isobuilder test-vm ISO              arranca la ISO en QEMU (UEFI; --bios para BIOS)
  isobuilder check                    comprueba que están las herramientas necesarias
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

from .core.build import BuildOptions, build, check_environment
from .core.plasma import capture_plasma
from .core.project import ProjectError, load_project, make_id
from .core.runner import BuildError, Event

BOLD, DIM, RED, GREEN, RESET = "\033[1m", "\033[2m", "\033[31m", "\033[32m", "\033[0m"


def _print_event(ev: Event) -> None:
    if ev.kind == "step":
        print(f"\n{BOLD}[{ev.index + 1}/{ev.total}] {ev.text}{RESET}", flush=True)
    elif ev.kind == "command":
        print(f"{DIM}$ {ev.text}{RESET}", flush=True)
    elif ev.kind == "line":
        print(f"  {ev.text}", flush=True)
    elif ev.kind == "auth":
        print(f"\n{BOLD}🔑 Se va a pedir la contraseña de administrador.{RESET}\n  {ev.text}", flush=True)
    elif ev.kind == "done":
        print(f"\n{GREEN}{BOLD}Listo:{RESET} {ev.text}", flush=True)


def cmd_new(args) -> int:
    from .core import hostinfo
    from .core.newproject import create_project
    dest = Path(args.dir).expanduser().resolve()
    try:
        toml = create_project(dest, args.name or dest.name,
                              hostinfo.detect(), make_id(dest.name), base=args.base)
    except ProjectError as exc:
        print(f"{RED}{exc}{RESET}")
        return 1
    print(f"Proyecto creado en {dest}\n  1. Edita distro.toml y catalog.toml"
          f"\n  2. isobuilder capture-plasma {toml}\n  3. isobuilder build {toml}")
    return 0


def cmd_capture(args) -> int:
    project = load_project(args.project)
    report = capture_plasma(Path(args.home), project.plasma_dir, project.id)
    print(f"Capturado en {project.plasma_dir}\n{report.summary()}")
    if not project.plasma_capture:
        print(f"{DIM}Para ofrecerlo en el instalador, pon «capture = true» en [plasma] de "
              f"{args.project}.{RESET}")
    if report.skipped:
        print(f"{DIM}Omitidos por seguridad: {', '.join(report.skipped[:10])}{RESET}")
    return 0


def cmd_build(args) -> int:
    project = load_project(args.project)
    opts = BuildOptions(dry_run=args.dry_run, skip_aur=args.skip_aur, skip_iso=args.skip_iso,
                        fast_compression=args.fast)
    try:
        build(project, _print_event, opts)
    except BuildError as exc:
        print(f"\n{RED}{BOLD}Error:{RESET} {exc}\nLog completo: {project.work_dir / 'build.log'}")
        return 1
    return 0


def cmd_check(args) -> int:
    problems = check_environment(args.base)
    for p in problems:
        print(f"{RED}✘{RESET} {p}")
    if not problems:
        print(f"{GREEN}✔{RESET} Todo lo necesario está instalado.")
    return 1 if problems else 0


def vm_command(iso: Path, disk: Path, bios: bool, gl: bool) -> list[str]:
    cmd = ["qemu-system-x86_64", "-enable-kvm", "-m", "4096", "-smp", "4", "-cpu", "host",
           "-cdrom", str(iso), "-boot", "order=d,menu=on",
           "-drive", f"file={disk},if=virtio,format=qcow2",
           "-nic", "user,model=virtio-net-pci", "-device", "virtio-tablet"]
    if gl:
        cmd += ["-device", "virtio-vga-gl", "-display", "gtk,gl=on"]
    else:
        cmd += ["-vga", "std"]
    if not bios:
        cmd += ["-drive", "if=pflash,format=raw,readonly=on,file=/usr/share/edk2/x64/OVMF_CODE.4m.fd"]
    return cmd


def cmd_test_vm(args) -> int:
    iso = Path(args.iso).expanduser().resolve()
    disk = Path(args.disk).expanduser().resolve()
    if not disk.exists():
        subprocess.run(["qemu-img", "create", "-f", "qcow2", str(disk), args.size], check=True)
    if not args.qemu:
        from .core import vm
        if vm.libvirt_available():
            ok, msg = vm.start(args.name or iso.name.split("-")[0], iso, disk, args.bios, not args.no_gl)
            print(msg)
            if ok:
                return 0
    cmd = vm_command(iso, disk, args.bios, not args.no_gl)
    print("$ " + " ".join(cmd))
    return subprocess.call(cmd)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="isobuilder", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("new", help="crear un proyecto de ejemplo")
    p.add_argument("dir")
    p.add_argument("--name", help="nombre visible de la distro")
    p.add_argument("--base", choices=("arch", "void"), default="arch",
                   help="de qué distro sale la ISO (por defecto, Arch)")
    p.set_defaults(func=cmd_new)

    p = sub.add_parser("capture-plasma", help="copiar tu configuración de Plasma al proyecto")
    p.add_argument("project")
    p.add_argument("--home", default="~", help="carpeta personal de origen (por defecto, la tuya)")
    p.set_defaults(func=cmd_capture)

    p = sub.add_parser("build", help="generar la ISO")
    p.add_argument("project")
    p.add_argument("--dry-run", action="store_true", help="mostrar lo que se haría")
    p.add_argument("--skip-aur", action="store_true", help="no compilar paquetes de AUR")
    p.add_argument("--skip-iso", action="store_true", help="todo menos mkarchiso")
    p.add_argument("--fast", action="store_true",
                   help="compresión rápida (zstd): mucho más rápido, ISO algo mayor; para probar")
    p.set_defaults(func=cmd_build)

    p = sub.add_parser("test-vm", help="probar una ISO en QEMU")
    p.add_argument("iso")
    p.add_argument("--disk", default="isobuilder-test.qcow2")
    p.add_argument("--size", default="40G")
    p.add_argument("--bios", action="store_true", help="arranque BIOS en vez de UEFI")
    p.add_argument("--no-gl", action="store_true", help="gráfica sin aceleración (prueba el respaldo)")
    p.add_argument("--qemu", action="store_true", help="qemu a secas, sin libvirt ni virt-manager")
    p.add_argument("--name", help="la VM se llama isobuilder-<nombre> en virt-manager "
                                  "(por defecto, el id de la distro, sacado del nombre de la ISO)")
    p.set_defaults(func=cmd_test_vm)

    p = sub.add_parser("check", help="comprobar herramientas")
    p.add_argument("--base", choices=("arch", "void"), default="arch")
    p.set_defaults(func=cmd_check)

    args = ap.parse_args(argv)
    try:
        return args.func(args)
    except ProjectError as exc:
        print(f"{RED}Proyecto no válido:{RESET}\n{exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
