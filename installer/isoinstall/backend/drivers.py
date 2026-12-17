"""Elección automática de los mejores drivers para el hardware detectado.

Prioridad: que funcione bien, aunque sea privativo. Lo que solo está en AUR (ramas antiguas de
NVIDIA) lo compila el builder y lo mete en el repo local de la ISO; aquí solo se elige.

NVIDIA, por el ID PCI del chip (heurística por rangos de la familia; se puede forzar en la UI):
  Turing (GTX 16xx / RTX 20xx) y posteriores → nvidia-open (lo que recomienda NVIDIA); ya
                                               compilado para linux y linux-lts, DKMS con otros
  Maxwell, Pascal, Volta (GTX 9xx/10xx)      → nvidia-580xx-dkms (AUR, última rama que los soporta)
  Kepler (GTX 6xx/7xx)                      → nvidia-470xx-dkms (AUR)
  Fermi y anteriores                         → nouveau (libre; no hay privativo que funcione hoy)
"""

from __future__ import annotations

from dataclasses import dataclass, field

NVIDIA_VENDOR = "10de"
# Módulo abierto de NVIDIA ya compilado para cada kernel oficial: sin DKMS no hay que compilar
# nada al instalar (1-3 minutos menos) ni hacen falta los headers. Con otros kernels, DKMS.
NVIDIA_OPEN_PREBUILT = {"linux": "nvidia-open", "linux-lts": "nvidia-open-lts"}

NVIDIA_BRANCH_PACKAGES = {
    "open": {"pkgs": ["nvidia-open-dkms", "nvidia-utils", "nvidia-settings"],
             "lib32": ["lib32-nvidia-utils"]},
    # Las ramas antiguas van sin nvidia-XXXxx-settings (el panel de ajustes): para compilarlo hace
    # falta tener instalado ese mismo driver, y el builder no instala drivers en el equipo de quien
    # construye la ISO. El driver funciona igual sin el panel.
    "580xx": {"pkgs": ["nvidia-580xx-dkms", "nvidia-580xx-utils"],
              "lib32": ["lib32-nvidia-580xx-utils"]},
    "470xx": {"pkgs": ["nvidia-470xx-dkms", "nvidia-470xx-utils"],
              "lib32": ["lib32-nvidia-470xx-utils"]},
    "nouveau": {"pkgs": ["mesa", "vulkan-nouveau"], "lib32": ["lib32-mesa"]},
}
# Paquetes de AUR que el builder debe compilar para que la ISO sirva en cualquier NVIDIA.
NVIDIA_AUR_PACKAGES = [p for b in ("580xx", "470xx")
                       for p in NVIDIA_BRANCH_PACKAGES[b]["pkgs"] + NVIDIA_BRANCH_PACKAGES[b]["lib32"]]

# Broadcom que solo funcionan bien con el driver privativo `wl` (broadcom-wl-dkms).
BROADCOM_WL_IDS = {"4311", "4312", "4313", "4315", "4328", "4329", "432a", "432b", "432c", "432d",
                   "4331", "4353", "4357", "4358", "4359", "4360", "4365", "43a0", "43b1"}
LAPTOP_CHASSIS = {"8", "9", "10", "11", "14", "30", "31", "32"}


@dataclass(frozen=True)
class PciDevice:
    cls: str        # "0300" pantalla, "0302" 3D, "0280" red inalámbrica
    vendor: str
    device: str

    @property
    def is_display(self) -> bool:
        return self.cls.startswith("03")


@dataclass
class DriverPlan:
    packages: list[str] = field(default_factory=list)
    services: list[str] = field(default_factory=list)
    kernel_params: list[str] = field(default_factory=list)
    remove_kms_hook: bool = False
    nvidia_branch: str = ""
    notes: list[str] = field(default_factory=list)   # lo que se ha detectado, para el resumen

    def add(self, *pkgs: str) -> None:
        self.packages += [p for p in pkgs if p not in self.packages]


def nvidia_branch_for(device_id: str) -> str:
    try:
        d = int(device_id, 16)
    except ValueError:
        return "open"
    if d >= 0x1E00:
        return "open"
    if 0x1340 <= d <= 0x1DFF:
        return "580xx"
    if 0x0FC0 <= d <= 0x103F or 0x1180 <= d <= 0x11FF or 0x1280 <= d <= 0x12FF:
        return "470xx"
    return "nouveau"


def parse_lspci(lspci_mm_n: str) -> list[PciDevice]:
    """`lspci -mm -n`: 01:00.0 "0300" "10de" "2684" ..."""
    devices = []
    for line in lspci_mm_n.splitlines():
        parts = [p.strip('"') for p in line.split()]
        if len(parts) >= 4:
            devices.append(PciDevice(parts[1].lower(), parts[2].lower(), parts[3].lower()))
    return devices


def choose_drivers(pci: list[PciDevice], cpu_vendor: str, laptop: bool, multilib: bool,
                   nvidia_override: str = "auto", kernel: str = "linux") -> DriverPlan:
    plan = DriverPlan()
    # Base de firmware y audio: cubre casi todo el Wi-Fi (Intel, Realtek, MediaTek, Atheros)
    # y el sonido de portátiles modernos (Intel SOF).
    plan.add("linux-firmware", "sof-firmware", "alsa-firmware", "alsa-ucm-conf", "fwupd")

    display = [d for d in pci if d.is_display]
    vendors = {d.vendor for d in display}

    if "1002" in vendors:
        plan.add("mesa", "vulkan-radeon", "libva-mesa-driver")
        if multilib:
            plan.add("lib32-mesa", "lib32-vulkan-radeon")
        plan.notes.append("Gráfica AMD: mesa + Vulkan (RADV)")
    if "8086" in vendors:
        plan.add("mesa", "vulkan-intel", "intel-media-driver")
        if multilib:
            plan.add("lib32-mesa", "lib32-vulkan-intel")
        plan.notes.append("Gráfica Intel: mesa + Vulkan (ANV) + VA-API")

    nvidia = [d for d in display if d.vendor == NVIDIA_VENDOR]
    if nvidia:
        branch = nvidia_override if nvidia_override != "auto" else nvidia_branch_for(nvidia[0].device)
        plan.nvidia_branch = branch
        info = NVIDIA_BRANCH_PACKAGES[branch]
        pkgs = info["pkgs"]
        if branch == "open" and kernel in NVIDIA_OPEN_PREBUILT:
            pkgs = [NVIDIA_OPEN_PREBUILT[kernel] if p == "nvidia-open-dkms" else p for p in pkgs]
        plan.add(*pkgs)
        if multilib:
            plan.add(*info["lib32"])
        if branch != "nouveau":
            plan.remove_kms_hook = True          # que nouveau no se cargue en el initramfs
            plan.kernel_params += ["nvidia-drm.modeset=1",
                                   "nvidia.NVreg_PreserveVideoMemoryAllocations=1"]
            plan.services += ["nvidia-suspend", "nvidia-hibernate", "nvidia-resume"]
            plan.add("egl-wayland", "libva-nvidia-driver")
        plan.notes.append(f"Gráfica NVIDIA (chip {nvidia[0].device}): driver {branch}")
        if vendors & {"8086", "1002"}:
            plan.add("nvidia-prime", "switcheroo-control")
            plan.services.append("switcheroo-control")
            plan.notes.append("Gráficos híbridos: prime-run y cambio de GPU desde el escritorio")

    if not display or vendors <= {"1af4", "1234", "15ad", "80ee", "1b36"}:
        plan.add("mesa")

    for d in pci:
        if d.vendor == "14e4" and d.device in BROADCOM_WL_IDS:
            plan.add("broadcom-wl-dkms")
            plan.notes.append(f"Wi-Fi Broadcom {d.device}: driver privativo wl")
            break

    if laptop:
        plan.add("power-profiles-daemon", "xf86-input-libinput", "iio-sensor-proxy", "brightnessctl")
        plan.services.append("power-profiles-daemon")
        if cpu_vendor == "intel":
            plan.add("thermald")
            plan.services.append("thermald")
        plan.notes.append("Portátil: touchpad (libinput, tocar para clic), energía y sensores")
    return plan


TOUCHPAD_XORG = """Section "InputClass"
    Identifier "touchpad"
    MatchIsTouchpad "on"
    Driver "libinput"
    Option "Tapping" "on"
    Option "NaturalScrolling" "true"
    Option "DisableWhileTyping" "on"
EndSection
"""
