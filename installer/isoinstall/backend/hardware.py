"""Detección del hardware del equipo donde se instala (solo lectura)."""

from __future__ import annotations

import json
import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from .drivers import PciDevice, parse_lspci

ESP_GUID = "c12a7328-f81f-11d2-ba4b-00a0c93ec93b"
BIOS_BOOT_GUID = "21686148-6449-6e6f-744e-656564454649"
MIB = 1024 * 1024
GIB = 1024 * MIB


@dataclass
class Partition:
    path: str
    number: int
    start: int          # sectores
    size: int           # sectores
    type_guid: str = ""
    partuuid: str = ""
    fstype: str = ""
    label: str = ""
    mountpoint: str = ""

    @property
    def is_esp(self) -> bool:
        return self.type_guid.lower() in (ESP_GUID, "ef")      # "ef": en discos MBR


@dataclass
class Disk:
    path: str
    size: int                       # bytes
    model: str = ""
    removable: bool = False
    table: str = ""                 # gpt, dos o "" (vacío)
    sector_size: int = 512
    partitions: list[Partition] = field(default_factory=list)
    # Hueco libre más grande (inicio, tamaño), en sectores; para "junto a otro sistema".
    largest_free: tuple[int, int] = (0, 0)

    @property
    def largest_free_bytes(self) -> int:
        return self.largest_free[1] * self.sector_size

    @property
    def esp(self) -> Partition | None:
        return next((p for p in self.partitions if p.is_esp), None)

    def next_partition_number(self) -> int:
        used = {p.number for p in self.partitions}
        n = 1
        while n in used:
            n += 1
        return n

    def describe(self) -> str:
        model = f" {self.model}" if self.model else ""
        return f"{self.path}{model} ({human_size(self.size)})"


@dataclass
class Hardware:
    uefi: bool
    cpu_vendor: str = ""            # intel, amd
    gpus: list[str] = field(default_factory=list)  # nvidia, amd, intel, vm (para mostrar)
    virtual_machine: str = ""       # kvm, oracle, vmware... o ""
    disks: list[Disk] = field(default_factory=list)
    pci: list[PciDevice] = field(default_factory=list)
    laptop: bool = False

    def disk(self, path: str) -> Disk | None:
        return next((d for d in self.disks if d.path == path), None)


def partition_path(device: str, number: int) -> str:
    """/dev/sda + 2 → /dev/sda2 ; /dev/nvme0n1 + 2 → /dev/nvme0n1p2."""
    sep = "p" if device[-1:].isdigit() else ""
    return f"{device}{sep}{number}"


def partition_disk(path: str) -> str:
    """/dev/sda2 → /dev/sda ; /dev/nvme0n1p2 → /dev/nvme0n1 (lo contrario de partition_path)."""
    base = path.rstrip("0123456789")
    return base[:-1] if base.endswith("p") and base[-2:-1].isdigit() else base


def human_size(n: int) -> str:
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if n < 1024 or unit == "TiB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return str(n)


# --- detección real -----------------------------------------------------------


def _run(*argv: str) -> str:
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=20).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def detect() -> Hardware:
    hw = Hardware(uefi=Path("/sys/firmware/efi").is_dir())
    hw.cpu_vendor = _cpu_vendor()
    lspci = _run("lspci", "-mm", "-n")
    hw.gpus = _gpus(lspci)
    hw.pci = parse_lspci(lspci)
    hw.laptop = _is_laptop()
    hw.virtual_machine = _run("systemd-detect-virt").strip() or _dmi_virt()
    if hw.virtual_machine == "none":
        hw.virtual_machine = ""
    hw.disks = detect_disks()
    return hw


# Sin systemd (Void) no hay systemd-detect-virt: se mira el fabricante que da la DMI, con los
# mismos nombres que usa systemd-detect-virt.
DMI_VIRT = {"qemu": "kvm", "innotek gmbh": "oracle", "vmware, inc.": "vmware"}


def _dmi_virt() -> str:
    try:
        vendor = Path("/sys/class/dmi/id/sys_vendor").read_text().strip().lower()
    except OSError:
        return ""
    return DMI_VIRT.get(vendor, "")


def _cpu_vendor() -> str:
    try:
        text = Path("/proc/cpuinfo").read_text()
    except OSError:
        return ""
    if "GenuineIntel" in text:
        return "intel"
    if "AuthenticAMD" in text:
        return "amd"
    return ""


def _is_laptop() -> bool:
    from .drivers import LAPTOP_CHASSIS
    try:
        chassis = Path("/sys/class/dmi/id/chassis_type").read_text().strip()
    except OSError:
        chassis = ""
    return chassis in LAPTOP_CHASSIS or any(Path("/sys/class/power_supply").glob("BAT*"))


def _gpus(lspci_mm_n: str) -> list[str]:
    """Analiza `lspci -mm -n`: la clase 03xx es pantalla; el fabricante, el id PCI."""
    vendors = {"10de": "nvidia", "1002": "amd", "8086": "intel",
               "1af4": "vm", "1234": "vm", "15ad": "vm", "80ee": "vm", "1b36": "vm"}
    found: list[str] = []
    for line in lspci_mm_n.splitlines():
        parts = [p.strip('"') for p in line.split()]
        if len(parts) >= 3 and parts[1].startswith("03"):
            kind = vendors.get(parts[2].lower())
            if kind and kind not in found:
                found.append(kind)
    return found


def _live_medium_disks() -> set[str]:
    """El USB/CD desde el que arranca la ISO no se ofrece como destino."""
    from .distro import live_medium_mount
    mount = live_medium_mount()
    out = _run("findmnt", "-n", "-o", "SOURCE", str(mount)).strip() if mount else ""
    if not out:
        return set()
    parent = _run("lsblk", "-n", "-o", "PKNAME", out).strip()
    return {out, f"/dev/{parent}"} if parent else {out}


def detect_disks() -> list[Disk]:
    # --tree: sin la columna NAME, lsblk devuelve el JSON plano y las particiones no van en
    # «children»; entonces se quedarían sin fstype/etiqueta y parecerían desconocidas.
    data = _run("lsblk", "-J", "--tree", "-b",
                "-o", "PATH,SIZE,TYPE,MODEL,RM,RO,FSTYPE,LABEL,MOUNTPOINT,PARTTYPE")
    return parse_lsblk(data, exclude=_live_medium_disks(), sfdisk=lambda p: _run("sfdisk", "-J", p))


def parse_lsblk(data: str, exclude: set[str], sfdisk) -> list[Disk]:
    try:
        tree = json.loads(data)["blockdevices"]
    except (ValueError, KeyError):
        return []
    disks: list[Disk] = []
    for dev in tree:
        if dev.get("type") != "disk" or dev.get("ro") or dev["path"] in exclude:
            continue
        if dev["path"].startswith(("/dev/zram", "/dev/loop", "/dev/sr", "/dev/fd")):
            continue
        disk = Disk(path=dev["path"], size=int(dev["size"]), model=(dev.get("model") or "").strip(),
                    removable=bool(dev.get("rm")))
        children = {c["path"]: c for c in dev.get("children", [])}
        if not children:
            # Por si lsblk devuelve el JSON plano (sin NAME ni --tree): cada partición va suelta.
            children = {c["path"]: c for c in tree
                        if c.get("type") == "part"
                        and partition_disk(c["path"]) == disk.path}
        _apply_sfdisk(disk, sfdisk(disk.path), children)
        disks.append(disk)
    return disks


def _apply_sfdisk(disk: Disk, sfdisk_json: str, children: dict) -> None:
    try:
        pt = json.loads(sfdisk_json)["partitiontable"]
    except (ValueError, KeyError):
        disk.largest_free = (2048, disk.size // disk.sector_size - 2048 - 34)
        return
    disk.table = pt.get("label", "")
    disk.sector_size = int(pt.get("sectorsize", 512))
    for p in pt.get("partitions", []):
        node = p["node"]
        num = int("".join(ch for ch in node[len(disk.path):] if ch.isdigit()) or 0)
        child = children.get(node, {})
        disk.partitions.append(Partition(
            path=node, number=num, start=int(p["start"]), size=int(p["size"]),
            type_guid=str(p.get("type", "")).lower(), partuuid=str(p.get("uuid", "")).lower(),
            fstype=child.get("fstype") or "",
            label=child.get("label") or "", mountpoint=child.get("mountpoint") or ""))
    first = int(pt.get("firstlba", 2048))
    last = int(pt.get("lastlba", disk.size // disk.sector_size - 34))
    disk.largest_free = largest_gap(disk.partitions, first, last)


def largest_gap(parts: list[Partition], first: int, last: int) -> tuple[int, int]:
    """Hueco libre más grande, alineado a 1 MiB (2048 sectores de 512)."""
    best = (0, 0)
    cursor = first
    for p in sorted(parts, key=lambda p: p.start):
        if p.start > cursor:
            best = max(best, _aligned(cursor, p.start - 1), key=lambda g: g[1])
        cursor = max(cursor, p.start + p.size)
    if last >= cursor:
        best = max(best, _aligned(cursor, last), key=lambda g: g[1])
    return best


def _aligned(start: int, end: int) -> tuple[int, int]:
    a = (start + 2047) // 2048 * 2048
    return (a, max(0, end - a + 1))


def is_root() -> bool:
    return os.geteuid() == 0
