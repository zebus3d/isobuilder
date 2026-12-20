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


# Los mismos papeles con los nombres de cada base. Void (repos nonfree y multilib/nonfree): las
# ramas de NVIDIA son nvidia (Turing y posteriores), nvidia580 y nvidia470, todas DKMS; los
# paquetes de 32 bits acaban en -32bit; egl-wayland y el módulo DRM ya vienen dentro de nvidia.
ROLE_PACKAGES = {
    "arch": {
        "firmware": ["linux-firmware", "sof-firmware", "alsa-firmware", "alsa-ucm-conf", "fwupd"],
        "amd": ["mesa", "vulkan-radeon", "libva-mesa-driver"], "amd32": ["lib32-mesa", "lib32-vulkan-radeon"],
        "intel": ["mesa", "vulkan-intel", "intel-media-driver"], "intel32": ["lib32-mesa", "lib32-vulkan-intel"],
        "nvidia_extra": ["egl-wayland", "libva-nvidia-driver"],
        "hybrid": ["nvidia-prime", "switcheroo-control"],
        "generic": ["mesa"],
        "broadcom": ["broadcom-wl-dkms"],
        "laptop": ["power-profiles-daemon", "xf86-input-libinput", "iio-sensor-proxy", "brightnessctl"],
    },
    "void": {
        "firmware": ["linux-firmware", "sof-firmware", "alsa-firmware", "alsa-ucm-conf", "fwupd"],
        "amd": ["mesa-dri", "mesa-vulkan-radeon", "mesa-vaapi"],
        "amd32": ["mesa-dri-32bit", "mesa-vulkan-radeon-32bit"],
        "intel": ["mesa-dri", "mesa-vulkan-intel", "intel-media-driver"],
        "intel32": ["mesa-dri-32bit", "mesa-vulkan-intel-32bit"],
        "nvidia_extra": ["nvidia-vaapi-driver"],
        "hybrid": ["switcheroo-control"],
        "generic": ["mesa-dri"],
        "broadcom": ["broadcom-wl-dkms"],
        "laptop": ["power-profiles-daemon", "xf86-input-libinput", "iio-sensor-proxy", "brightnessctl"],
    },
}
VOID_NVIDIA_BRANCH_PACKAGES = {
    "open": {"pkgs": ["nvidia"], "lib32": ["nvidia-libs-32bit"]},
    "580xx": {"pkgs": ["nvidia580"], "lib32": ["nvidia580-libs-32bit"]},
    "470xx": {"pkgs": ["nvidia470"], "lib32": ["nvidia470-libs-32bit"]},
    "nouveau": {"pkgs": ["mesa-dri", "mesa-nouveau-dri", "mesa-vulkan-nouveau"],
                "lib32": ["mesa-dri-32bit", "mesa-nouveau-dri-32bit"]},
}
# Los de NVIDIA en Void compilan su módulo con DKMS: necesitan los headers del kernel.
VOID_DKMS_PACKAGES = {"nvidia", "nvidia580", "nvidia470", "nvidia390", "broadcom-wl-dkms"}


def choose_drivers(pci: list[PciDevice], cpu_vendor: str, laptop: bool, multilib: bool,
                   nvidia_override: str = "auto", kernel: str = "linux", base: str = "arch") -> DriverPlan:
    void = base == "void"
    names = ROLE_PACKAGES["void" if void else "arch"]
    plan = DriverPlan()
    # Base de firmware y audio: cubre casi todo el Wi-Fi (Intel, Realtek, MediaTek, Atheros)
    # y el sonido de portátiles modernos (Intel SOF).
    plan.add(*names["firmware"])

    display = [d for d in pci if d.is_display]
    vendors = {d.vendor for d in display}

    if "1002" in vendors:
        plan.add(*names["amd"])
        if multilib:
            plan.add(*names["amd32"])
        plan.notes.append("Gráfica AMD: mesa + Vulkan (RADV)")
    if "8086" in vendors:
        plan.add(*names["intel"])
        if multilib:
            plan.add(*names["intel32"])
        plan.notes.append("Gráfica Intel: mesa + Vulkan (ANV) + VA-API")

    nvidia = [d for d in display if d.vendor == NVIDIA_VENDOR]
    if nvidia:
        branch = nvidia_override if nvidia_override != "auto" else nvidia_branch_for(nvidia[0].device)
        plan.nvidia_branch = branch
        info = (VOID_NVIDIA_BRANCH_PACKAGES if void else NVIDIA_BRANCH_PACKAGES)[branch]
        pkgs = info["pkgs"]
        if not void and branch == "open" and kernel in NVIDIA_OPEN_PREBUILT:
            pkgs = [NVIDIA_OPEN_PREBUILT[kernel] if p == "nvidia-open-dkms" else p for p in pkgs]
        plan.add(*pkgs)
        if multilib:
            plan.add(*info["lib32"])
        if branch != "nouveau":
            plan.kernel_params += ["nvidia-drm.modeset=1",
                                   "nvidia.NVreg_PreserveVideoMemoryAllocations=1"]
            if not void:
                plan.remove_kms_hook = True      # que nouveau no se cargue en el initramfs
                # Los de suspender son unidades de systemd: en Void (runit) no existen.
                plan.services += ["nvidia-suspend", "nvidia-hibernate", "nvidia-resume"]
            plan.add(*names["nvidia_extra"])
        plan.notes.append(f"Gráfica NVIDIA (chip {nvidia[0].device}): driver {branch}")
        if vendors & {"8086", "1002"}:
            plan.add(*names["hybrid"])
            plan.services.append("switcheroo-control")
            plan.notes.append("Gráficos híbridos: prime-run y cambio de GPU desde el escritorio")

    if not display or vendors <= {"1af4", "1234", "15ad", "80ee", "1b36"}:
        plan.add(*names["generic"])

    for d in pci:
        if d.vendor == "14e4" and d.device in BROADCOM_WL_IDS:
            plan.add(*names["broadcom"])
            plan.notes.append(f"Wi-Fi Broadcom {d.device}: driver privativo wl")
            break

    if laptop:
        plan.add(*names["laptop"])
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
