"""Editor de particiones: el modelo (sin interfaz) y lo que el plan ejecuta con él."""

from isoinstall.backend import partedit as pe
from isoinstall.backend.config import DiskConfig, InstallConfig, UserConfig
from isoinstall.backend.desktop import load_profiles
from isoinstall.backend.catalog import load_catalog
from isoinstall.backend.hardware import BIOS_BOOT_GUID, ESP_GUID, GIB, MIB, Disk, Hardware, Partition
from isoinstall.backend.plan import build_plan

PROFILES = load_profiles()
CATALOG = load_catalog()
WIN = "ebd0a0a2-b9e5-4433-87c0-68b6b72699c7"


def windows_disk():
    parts = [Partition("/dev/nvme0n1p1", 1, 2048, 200 * MIB // 512, ESP_GUID, "e1", "vfat"),
             Partition("/dev/nvme0n1p2", 2, 411648, 200 * GIB // 512, WIN, "w1", "ntfs", "Windows")]
    return Disk("/dev/nvme0n1", 500 * GIB, "SSD", table="gpt", partitions=parts)


def empty_disk():
    return Disk("/dev/sda", 100 * GIB, "Crucial")


def install_cfg(d: DiskConfig) -> InstallConfig:
    c = InstallConfig(hostname="caja", distro_id="zebusos", distro_name="ZebusOS",
                      user=UserConfig(username="ana", password="x"))
    c.disk = d
    d.mode = "manual"
    return c


def flat(plan):
    return "\n".join(a.display() for s in plan.steps for a in s.actions)


def test_regions_show_partitions_and_free_space_in_order():
    d = DiskConfig()
    rs = pe.regions(windows_disk(), d)
    assert [r.kind for r in rs] == ["part", "part", "free"]
    assert rs[2].start % pe.ALIGN == 0 and rs[2].size > 290 * GIB
    assert [r.kind for r in pe.regions(empty_disk(), d)] == ["free"]


def test_suggest_reuses_the_existing_efi_and_fills_the_gap():
    disk, d = windows_disk(), DiskConfig()
    msg = pe.suggest(disk, d, uefi=True, root_fs="btrfs", all_disks=[disk])
    assert "EFI que ya hay" in msg
    uses = {a.path: (a.mountpoint, a.format) for a in d.partitions}
    assert uses["/dev/nvme0n1p1"] == ("/efi", False)          # la de Windows, sin formatear
    assert uses["/dev/nvme0n1p3"] == ("/", True)
    assert [n.number for n in d.create] == [3]
    assert install_cfg(d).validate(True) == []


def test_suggest_on_empty_disk_creates_efi_and_root():
    disk, d = empty_disk(), DiskConfig()
    pe.suggest(disk, d, uefi=True, root_fs="ext4", all_disks=[disk])
    efi, root = d.create
    assert (efi.number, efi.type_code, efi.start) == (1, "ef00", 2048)
    assert (efi.end - efi.start + 1) * 512 == GIB
    assert root.start == efi.end + 1 and root.type_code == "8304"


def test_bios_on_gpt_gets_a_bios_boot_partition():
    disk, d = empty_disk(), DiskConfig()
    pe.suggest(disk, d, uefi=False, root_fs="ext4", all_disks=[disk])
    assert [n.type_code for n in d.create] == ["ef02", "8304"]
    assert pe.has_bios_boot(disk, d)


def test_delete_frees_space_and_new_partitions_take_free_numbers():
    disk, d = windows_disk(), DiskConfig()
    win = pe.regions(disk, d)[1]
    pe.remove(win, d)
    rs = pe.regions(disk, d)
    assert [r.kind for r in rs] == ["part", "free"]           # el hueco se junta con el del final
    new = pe.create(disk, rs[1], 50 * GIB, "/home", "ext4", d)
    assert new.number == 2 and (new.end + 1) % pe.ALIGN == 0
    assert d.partitions[-1].mountpoint == "/home" and d.partitions[-1].format
    pe.remove(pe.regions(disk, d)[1], d)                      # quitar una nueva: deja de crearse
    assert d.create == [] and d.delete == ["/dev/nvme0n1p2"]
    pe.reset(disk, d)
    assert d.delete == [] and d.wipe == []


def test_wipe_and_mbr_rules():
    disk = windows_disk()
    disk.table = "dos"
    d = DiskConfig()
    assert not pe.editable(disk, d)
    assert pe.suggest(disk, d, True, "btrfs", [disk]).startswith("!")
    pe.wipe(disk, d)
    assert pe.editable(disk, d) and [r.kind for r in pe.regions(disk, d)] == ["free"]


def test_plan_runs_the_changes_before_formatting():
    disk, d = windows_disk(), DiskConfig()
    pe.remove(pe.regions(disk, d)[1], d)                      # adiós Windows
    pe.suggest(disk, d, uefi=True, root_fs="btrfs", all_disks=[disk])
    hw = Hardware(uefi=True, disks=[disk])
    text = flat(build_plan(install_cfg(d), hw, PROFILES, CATALOG))
    new = d.create[0]
    order = ["sgdisk -d2 /dev/nvme0n1",
             f"sgdisk -n{new.number}:{new.start}:{new.end} -t{new.number}:8304",
             "partprobe /dev/nvme0n1", f"mkfs.btrfs -f -L root {new.path}"]
    pos = [text.index(o) for o in order]
    assert pos == sorted(pos)
    assert "mkfs.fat" not in text                             # la EFI de Windows se respeta
    assert any("borrar /dev/nvme0n1p2" == c for c in pe.changes(d, [disk]))


def test_plan_wipe_and_bios_boot_is_not_mounted():
    disk, d = empty_disk(), DiskConfig()
    pe.wipe(disk, d)
    pe.suggest(disk, d, uefi=False, root_fs="ext4", all_disks=[disk])
    d.snapshots = False                                       # ext4: sin snapshots
    text = flat(build_plan(install_cfg(d), Hardware(uefi=False, disks=[disk]), PROFILES, CATALOG))
    assert "sgdisk -o /dev/sda" in text and "-t1:ef02" in text
    assert "/dev/sda1 /mnt" not in text and "mkfs.ext4 -F -L root /dev/sda2" in text


def test_editor_changes_survive_json():
    disk, d = windows_disk(), DiskConfig()
    pe.suggest(disk, d, True, "btrfs", [disk])
    back = InstallConfig.from_dict(__import__("json").loads(install_cfg(d).to_json()))
    assert back.disk.create == d.create and back.disk.partitions == d.partitions


def test_bios_boot_guid_is_detected():
    disk = Disk("/dev/sda", 100 * GIB, table="gpt",
                partitions=[Partition("/dev/sda1", 1, 2048, 2048, BIOS_BOOT_GUID)])
    assert pe.has_bios_boot(disk, DiskConfig())


def test_busy_partitions_are_released_first():
    disk = windows_disk()
    disk.partitions.append(Partition("/dev/nvme0n1p3", 3, 500000000, 8 * GIB // 512, fstype="swap"))
    disk.partitions[1].mountpoint = "/run/media/win"
    d = DiskConfig()
    pe.wipe(disk, d)
    pe.suggest(disk, d, uefi=True, root_fs="btrfs", all_disks=[disk])
    text = flat(build_plan(install_cfg(d), Hardware(uefi=True, disks=[disk]), PROFILES, CATALOG))
    assert text.index("swapoff /dev/nvme0n1p3") < text.index("wipefs")
    assert text.index("umount -R /run/media/win") < text.index("wipefs")
