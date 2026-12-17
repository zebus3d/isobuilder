"""La máquina virtual de prueba, en libvirt para que también salga en virt-manager.

Va en la conexión de usuario (qemu:///session), no en la del sistema: así corre como tú y lee
la ISO y el disco de prueba en tu carpeta personal (la del sistema corre como libvirt-qemu, que
no puede entrar en /home). Se añade esa conexión a la lista de virt-manager para que aparezca ahí
y se pueda arrancar, cambiar o borrar desde él. Sin libvirt, se usa qemu a secas como siempre.
"""

from __future__ import annotations

import shutil
import subprocess
import uuid
from pathlib import Path

URI = "qemu:///session"
VM_GSETTINGS = ("org.virt-manager.virt-manager.connections", "uris")


# Resolución de arranque de la pantalla virtio (la de QEMU por defecto es 1280×800, que virt-manager
# estira y se ve grande y borrosa). Con virt-manager ajustando la VM a la ventana (resize_guest_in_
# virt_manager) cambia sola al tamaño de la ventana en cuanto el escritorio live arranca.
START_RESOLUTION = (1920, 1080)


def domain_name(distro_id: str) -> str:
    return f"isobuilder-{distro_id}"


def domain_uuid(name: str) -> str:
    """Siempre la misma para la misma VM: virt-manager guarda sus ajustes por VM (tamaño de la
    ventana, ajustar la VM a la ventana) con su UUID, y la VM se redefine en cada prueba."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"isobuilder:{name}"))


def libvirt_available() -> bool:
    if not (shutil.which("virt-install") and shutil.which("virsh")):
        return False
    try:
        return subprocess.run(["virsh", "-c", URI, "uri"], capture_output=True, timeout=20).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def display_render_node(sysfs: Path = Path("/sys/class/drm")) -> str | None:
    """El render node de la gráfica que pinta el escritorio (la de arranque, boot_vga=1).

    Con dos gráficas (portátil AMD/Intel + NVIDIA), libvirt elige un render node por su cuenta
    para SPICE con GL y puede coger la NVIDIA: la VM pinta allí y virt-manager, que dibuja con la
    integrada, no puede mostrar esos fotogramas y la pantalla de la VM sale en negro."""
    nodes = sorted(sysfs.glob("renderD*"))
    for node in nodes:
        try:
            if (node / "device" / "boot_vga").read_text().strip() == "1":
                return f"/dev/dri/{node.name}"
        except OSError:
            continue
    return f"/dev/dri/{nodes[0].name}" if len(nodes) == 1 else None


def virt_install_command(name: str, iso: Path, disk: Path, bios: bool, gl: bool,
                         memory_mib: int = 4096, cpus: int = 4,
                         rendernode: str | None = None) -> list[str]:
    """Lo mismo que la VM de qemu (4 GB, 4 núcleos, disco virtio, ratón de tableta), con la ISO
    primero en el arranque. UEFI sin Secure Boot: la ISO de archiso no está firmada."""
    cmd = ["virt-install", "--connect", URI, "--name", name, "--uuid", domain_uuid(name),
           "--memory", str(memory_mib),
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
        node = f",gl.rendernode={rendernode}" if rendernode else ""
        x, y = START_RESOLUTION
        cmd += ["--graphics", f"spice,gl.enable=yes{node},listen=none", "--video", "virtio,accel3d=yes",
                "--xml", f"./devices/video/model/resolution/@x={x}",
                "--xml", f"./devices/video/model/resolution/@y={y}"]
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


def resize_guest_in_virt_manager(name: str) -> None:
    """«Vista → Escalar la pantalla → Ajustar la VM a la ventana» activado para esta VM: el
    escritorio live toma la resolución real de la ventana en vez de verse estirado. Necesita
    spice-vdagent en la ISO (el canal del agente conectado); el cambio de modo lo hace virtio-gpu."""
    path = f"/org/virt-manager/virt-manager/vms/{domain_uuid(name).replace('-', '')}/"
    try:
        subprocess.run(["gsettings", "set", f"org.virt-manager.virt-manager.vm:{path}",
                        "resize-guest", "1"], capture_output=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        pass


def start(distro_id: str, iso: Path, disk: Path, bios: bool, gl: bool) -> tuple[bool, str]:
    """Define la VM de nuevo (la ISO o las opciones pueden haber cambiado), la arranca y abre su
    pantalla en virt-manager. Devuelve (ok, mensaje)."""
    name = domain_name(distro_id)
    remove_domain(name)
    r = subprocess.run(virt_install_command(name, iso, disk, bios, gl,
                                            rendernode=display_render_node() if gl else None),
                       capture_output=True,
                       text=True, timeout=120)
    if r.returncode != 0:
        lines = (r.stderr or r.stdout).strip().splitlines()
        return False, lines[-1] if lines else "virt-install falló"
    add_to_virt_manager()
    resize_guest_in_virt_manager(name)
    if shutil.which("virt-manager"):
        subprocess.Popen(["virt-manager", "--connect", URI, "--show-domain-console", name],
                         start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return True, f"Arrancada en virt-manager como «{name}» (conexión «QEMU/KVM sesión de usuario»)."
