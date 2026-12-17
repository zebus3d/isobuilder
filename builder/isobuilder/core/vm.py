"""La máquina virtual de prueba, en libvirt para que también salga en virt-manager.

Va en la conexión de usuario (qemu:///session), no en la del sistema: así corre como tú y lee
la ISO y el disco de prueba en tu carpeta personal (la del sistema corre como libvirt-qemu, que
no puede entrar en /home). Se añade esa conexión a la lista de virt-manager para que aparezca ahí
y se pueda arrancar, cambiar o borrar desde él. Sin libvirt, se usa qemu a secas como siempre.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

URI = "qemu:///session"
VM_GSETTINGS = ("org.virt-manager.virt-manager.connections", "uris")


def domain_name(distro_id: str) -> str:
    return f"isobuilder-{distro_id}"


def libvirt_available() -> bool:
    if not (shutil.which("virt-install") and shutil.which("virsh")):
        return False
    try:
        return subprocess.run(["virsh", "-c", URI, "uri"], capture_output=True, timeout=20).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def virt_install_command(name: str, iso: Path, disk: Path, bios: bool, gl: bool,
                         memory_mib: int = 4096, cpus: int = 4) -> list[str]:
    """Lo mismo que la VM de qemu (4 GB, 4 núcleos, disco virtio, ratón de tableta), con la ISO
    primero en el arranque. UEFI sin Secure Boot: la ISO de archiso no está firmada."""
    cmd = ["virt-install", "--connect", URI, "--name", name, "--memory", str(memory_mib),
           "--vcpus", str(cpus), "--cpu", "host-passthrough", "--osinfo", "archlinux",
           "--disk", f"path={iso},device=cdrom,readonly=on,boot.order=1",
           "--disk", f"path={disk},format=qcow2,bus=virtio,boot.order=2",
           "--network", "user,model=virtio", "--input", "tablet,bus=usb",
           "--import", "--noautoconsole"]
    if not bios:
        cmd += ["--boot", "uefi,firmware.feature0.name=secure-boot,firmware.feature0.enabled=no,"
                          "firmware.feature1.name=enrolled-keys,firmware.feature1.enabled=no,"
                          "bootmenu.enable=on"]
    else:
        cmd += ["--boot", "bootmenu.enable=on"]
    if gl:
        cmd += ["--graphics", "spice,gl.enable=yes,listen=none", "--video", "virtio,accel3d=yes"]
    else:
        cmd += ["--graphics", "spice", "--video", "vga"]
    return cmd


def _virsh(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["virsh", "-c", URI, *args], capture_output=True, text=True, timeout=60)


def remove_domain(name: str) -> None:
    """Apaga y quita la definición (no el disco de prueba: es del proyecto)."""
    if _virsh("dominfo", name).returncode != 0:
        return
    _virsh("destroy", name)
    _virsh("undefine", name, "--nvram")


def add_to_virt_manager() -> None:
    """Que virt-manager enseñe la conexión de usuario además de la del sistema."""
    schema, key = VM_GSETTINGS
    try:
        cur = subprocess.run(["gsettings", "get", schema, key], capture_output=True, text=True,
                             timeout=10).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return
    if not cur.startswith("[") or URI in cur:
        return
    uris = [u.strip().strip("'\"") for u in cur.strip("[]@as ").split(",") if u.strip()]
    value = "[" + ", ".join(f"'{u}'" for u in [*uris, URI]) + "]"
    subprocess.run(["gsettings", "set", schema, key, value], capture_output=True, timeout=10)


def start(distro_id: str, iso: Path, disk: Path, bios: bool, gl: bool) -> tuple[bool, str]:
    """Define la VM de nuevo (la ISO o las opciones pueden haber cambiado), la arranca y abre su
    pantalla en virt-manager. Devuelve (ok, mensaje)."""
    name = domain_name(distro_id)
    remove_domain(name)
    r = subprocess.run(virt_install_command(name, iso, disk, bios, gl), capture_output=True,
                       text=True, timeout=120)
    if r.returncode != 0:
        lines = (r.stderr or r.stdout).strip().splitlines()
        return False, lines[-1] if lines else "virt-install falló"
    add_to_virt_manager()
    if shutil.which("virt-manager"):
        subprocess.Popen(["virt-manager", "--connect", URI, "--show-domain-console", name],
                         start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return True, f"Arrancada en virt-manager como «{name}» (conexión «QEMU/KVM sesión de usuario»)."
