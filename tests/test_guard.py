"""Comprobaciones de seguridad del disco al instalar (backend/guard.py) y su sitio en el plan."""

import json

import pytest

from isoinstall.backend import guard
from isoinstall.backend import partedit as pe
from isoinstall.backend.actions import Cmd, Guard
from isoinstall.backend.catalog import load_catalog
from isoinstall.backend.config import DiskConfig, InstallConfig, UserConfig
from isoinstall.backend.desktop import load_profiles
from isoinstall.backend.disk import PlanError
from isoinstall.backend.hardware import ESP_GUID, GIB, MIB, Disk, Hardware, Partition
from isoinstall.backend.plan import build_plan

PROFILES, CATALOG = load_profiles(), load_catalog()
WIN = "ebd0a0a2-b9e5-4433-87c0-68b6b72699c7"


def windows_disk(**kw):
    parts = [Partition("/dev/nvme0n1p1", 1, 2048, 200 * MIB // 512, ESP_GUID, "e1", "vfat"),
             Partition("/dev/nvme0n1p2", 2, 411648, 200 * GIB // 512, WIN, "w1", "ntfs", "Windows")]
    return Disk("/dev/nvme0n1", 500 * GIB, "SSD", table=kw.get("table", "gpt"), partitions=parts)


def cfg(d: DiskConfig, mode="manual") -> InstallConfig:
    c = InstallConfig(hostname="caja", distro_id="x", distro_name="X",
                      user=UserConfig(username="ana", password="x"))
    c.disk = d
    d.mode = mode
    return c


def disk_actions(plan):
    return next(s for s in plan.steps if s.key == "disk").actions


# --- same-disks --------------------------------------------------------------------------------

def test_same_disks_passes_when_nothing_changed():
    snap = guard.snapshot([windows_disk()])
    assert guard.check_same_disks(snap, read=lambda: [windows_disk()]) == []


def test_same_disks_catches_partitions_changed_by_another_program():
    snap = guard.snapshot([windows_disk()])
    changed = windows_disk()
    changed.partitions[1].size -= 2048                        # p. ej. encogida en GParted
    assert "han cambiado" in guard.check_same_disks(snap, read=lambda: [changed])[0]


def test_same_disks_catches_another_disk_under_the_same_name():
    snap = guard.snapshot([windows_disk()])
    other = Disk("/dev/nvme0n1", 1000 * GIB, "Otro")          # se cambió el orden de los discos
    assert "otro disco" in guard.check_same_disks(snap, read=lambda: [other])[0]
    assert "ya no está" in guard.check_same_disks(snap, read=lambda: [])[0]


def test_run_raises_with_a_hint():
    with pytest.raises(guard.GuardFailed, match="No se ha tocado ningún disco"):
        guard.CHECKS["same-disks"] = lambda p: ["algo"]
        try:
            guard.run("same-disks", "[]")
        finally:
            guard.CHECKS["same-disks"] = guard.check_same_disks


# --- not-busy ----------------------------------------------------------------------------------

def test_not_busy_finds_mounts_swap_and_holders(monkeypatch):
    monkeypatch.setattr(guard, "_mounted_sources", lambda: {"/dev/sda2"})
    monkeypatch.setattr(guard, "_swaps", lambda: {"/dev/sda3"})
    monkeypatch.setattr(guard, "_holders", lambda d: ["dm-0"] if d == "/dev/sda4" else [])
    monkeypatch.setattr(guard, "_children", lambda d: ["/dev/sda1", "/dev/sda2", "/dev/sda3"])
    monkeypatch.setattr("isoinstall.backend.guard.Path.resolve", lambda self: self)
    out = guard.check_not_busy(json.dumps({"disks": ["/dev/sda"], "parts": ["/dev/sda4"]}))
    assert any("/dev/sda2 sigue montada" in p for p in out)
    assert any("/dev/sda3 se está usando como swap" in p for p in out)
    assert any("/dev/sda4 está en uso por dm-0" in p for p in out)
    assert not any("/dev/sda1" in p for p in out)


# --- kernel-sees -------------------------------------------------------------------------------

def test_kernel_sees_compares_kernel_with_the_written_table():
    payload = json.dumps({"/dev/sda": [[1, "/dev/sda1"], [2, "/dev/sda2"]]})
    table = lambda d: {1: (MIB, GIB), 2: (GIB + MIB, 50 * GIB)}
    ok = {"/dev/sda1": (MIB, GIB), "/dev/sda2": (GIB + MIB, 50 * GIB)}
    assert guard.check_kernel_sees(payload, tries=1, table=table, geometry=ok.get) == []
    stale = {"/dev/sda1": (MIB, GIB), "/dev/sda2": (GIB + MIB, 20 * GIB)}   # la tabla vieja
    out = guard.check_kernel_sees(payload, tries=1, table=table, geometry=stale.get)
    assert out and "otro sitio" in out[0]
    assert "no está en la tabla" in guard.check_kernel_sees(
        payload, tries=1, table=lambda d: {1: (MIB, GIB)}, geometry=ok.get)[0]


# --- en el plan --------------------------------------------------------------------------------

def test_auto_checks_before_wiping_and_before_formatting():
    disk = windows_disk()
    d = DiskConfig(device=disk.path)
    acts = disk_actions(build_plan(cfg(d, "auto"), Hardware(uefi=True, disks=[disk]), PROFILES, CATALOG))
    kinds = [a.kind if isinstance(a, Guard) else a.argv[0] for a in acts]
    assert kinds.index("same-disks") == 0
    assert kinds.index("not-busy") < kinds.index("wipefs") < kinds.index("sgdisk")
    assert kinds.index("sgdisk") < kinds.index("kernel-sees") < kinds.index("mkfs.fat")
    busy = json.loads(next(a for a in acts if isinstance(a, Guard) and a.kind == "not-busy").payload)
    assert busy["disks"] == [disk.path]
    # firmas viejas fuera de las particiones nuevas antes de formatear
    assert ("wipefs", "-a", "/dev/nvme0n1p2") in [a.argv for a in acts if isinstance(a, Cmd)]


def test_manual_checks_what_is_deleted_and_what_the_kernel_sees():
    disk, d = windows_disk(), DiskConfig()
    pe.remove(pe.regions(disk, d)[1], d)                      # borra Windows
    pe.suggest(disk, d, uefi=True, root_fs="btrfs", all_disks=[disk])
    acts = disk_actions(build_plan(cfg(d), Hardware(uefi=True, disks=[disk]), PROFILES, CATALOG))
    guards = {a.kind: json.loads(a.payload) for a in acts if isinstance(a, Guard)}
    assert "/dev/nvme0n1p2" in guards["not-busy"]["parts"]
    seen = dict((p, n) for n, p in guards["kernel-sees"]["/dev/nvme0n1"])
    assert seen == {d.create[0].path: d.create[0].number, "/dev/nvme0n1p1": 1}
    assert [s["path"] for s in json.loads(next(
        a.payload for a in acts if isinstance(a, Guard) and a.kind == "same-disks"))] == [disk.path]


def test_manual_never_creates_or_deletes_on_mbr():
    disk, d = windows_disk(table="dos"), DiskConfig()
    d.delete.append("/dev/nvme0n1p2")             # a mano: la interfaz ya no lo deja en MBR
    pe.assign("/dev/nvme0n1p1", "/efi", "vfat", False, d)
    d.create.append(pe.NewPartition("/dev/nvme0n1", 2, 411648, 411648 + 100 * GIB // 512,
                                    "/dev/nvme0n1p2", "u", "8304"))
    pe.assign("/dev/nvme0n1p2", "/", "btrfs", True, d)
    with pytest.raises(PlanError, match="MBR"):
        build_plan(cfg(d), Hardware(uefi=True, disks=[disk]), PROFILES, CATALOG)
