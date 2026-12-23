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


# --- sustituir otra distro conservando /home ------------------------------------------------------


def old_distro(home_fs="ext4", esp_type=ESP_GUID, table="gpt"):
    linux = "0fc63daf-8483-4772-8e79-3d69d8477de4"
    parts = [Partition("/dev/sda1", 1, 2048, GIB // 512, esp_type, "e1", "vfat"),
             Partition("/dev/sda2", 2, 3 * GIB // 512, 60 * GIB // 512, linux, "r1", "ext4", "vieja"),
             Partition("/dev/sda3", 3, 70 * GIB // 512, 300 * GIB // 512, linux, "h1", home_fs)]
    return Disk("/dev/sda", 500 * GIB, "SSD", table=table, partitions=parts)


def replace_distro(disk, root_fs="btrfs", **home):
    d = DiskConfig()
    pe.assign("/dev/sda1", "/efi", "vfat", False, d)
    pe.assign("/dev/sda2", "/", root_fs, True, d)
    pe.assign("/dev/sda3", "/home", home.pop("fs", disk.partitions[2].fstype), False, d, **home)
    d.snapshots = root_fs == "btrfs"
    return d


def plan_text(d, disk, uefi=True, **cfg):
    c = install_cfg(d)
    for k, v in cfg.items():
        setattr(c, k, v)
    return flat(build_plan(c, Hardware(uefi=uefi, disks=[disk]), PROFILES, CATALOG))


def test_own_home_is_kept_and_mounted_only_once():
    disk = old_distro()
    text = plan_text(replace_distro(disk), disk)
    assert not [ln for ln in text.splitlines() if "/dev/sda3" in ln and ("mkfs" in ln or "wipefs" in ln)]
    assert [ln for ln in text.splitlines() if ln.endswith(" /mnt/home")] == \
        ["mount --mkdir /dev/sda3 /mnt/home"]
    assert "@home" not in text and "subvol=@var_log" in text


def test_own_var_replaces_the_subvolumes_under_it():
    disk, d = old_distro(), DiskConfig()
    pe.assign("/dev/sda1", "/efi", "vfat", False, d)
    pe.assign("/dev/sda2", "/", "btrfs", True, d)
    pe.assign("/dev/sda3", "/var", "ext4", False, d)
    text = plan_text(d, disk)
    assert "@var_log" not in text and "@cache" not in text and "subvol=@home" in text


def test_home_in_a_btrfs_subvolume():
    disk = old_distro("btrfs")
    text = plan_text(replace_distro(disk, "ext4", subvol="@home"), disk)
    assert "mount --mkdir -o subvol=@home /dev/sda3 /mnt/home" in text


def test_propose_keeps_the_data_whenever_possible():
    _, root, home = old_distro().partitions
    assert pe.propose(home, "/home", "btrfs") == ("ext4", False)
    assert pe.propose(root, "/", "btrfs") == ("btrfs", True)
    assert pe.propose(old_distro().partitions[0], "/efi", "btrfs") == ("vfat", False)
    assert pe.propose(old_distro("ntfs").partitions[2], "/home", "btrfs") == ("btrfs", True)
    assert pe.propose(root, "/boot", "btrfs") == ("ext4", True)


def test_labels_when_formatting_and_when_keeping():
    disk = old_distro()
    d = replace_distro(disk, label="Archivos")
    pe.assign("/dev/sda2", "/", "ext4", True, d, "sistema")
    d.snapshots = False
    text = plan_text(d, disk)
    assert "mkfs.ext4 -F -L sistema /dev/sda2" in text and "e2label /dev/sda3 Archivos" in text
    assert text.index("e2label") < text.index("/mnt/home")
    disk.partitions[2].label = "Archivos"                     # ya la tenía: no se toca
    assert "e2label" not in plan_text(d, disk)
    pe.assign("/dev/sda3", "/home", "ext4", False, d, "x" * 17)
    assert any("demasiado larga" in e for e in install_cfg(d).validate(True))


def test_efi_partition_is_marked_as_such():
    linux = "0fc63daf-8483-4772-8e79-3d69d8477de4"
    disk = old_distro(esp_type=linux)
    text = plan_text(replace_distro(disk), disk)
    assert "sgdisk -t1:ef00 /dev/sda" in text and "mkfs.fat" not in text
    assert "-t1:ef00" not in plan_text(replace_distro(old_distro()), old_distro())
    mbr = old_distro(esp_type="83", table="dos")
    text = plan_text(replace_distro(mbr), mbr)
    assert "sfdisk --part-type /dev/sda 1 ef" in text and "sgdisk" not in text


def test_efi_with_a_separate_linux_boot():
    disk = old_distro()
    disk.partitions.append(Partition("/dev/sda4", 4, 800 * MIB, GIB // 512, "", "b1", "ext4"))
    d = replace_distro(disk)
    pe.assign("/dev/sda4", "/boot", "ext4", True, d)
    text = plan_text(d, disk)
    assert "mkfs.ext4 -F -L boot /dev/sda4" in text and "--efi-directory=/efi" in text
    pe.assign("/dev/sda1", "", "", False, d)
    assert any("EFI" in e for e in install_cfg(d).validate(True))


def test_systemd_boot_puts_the_efi_on_boot():
    disk = old_distro()
    d = replace_distro(disk, "ext4")
    text = plan_text(d, disk, bootloader="systemd-boot")
    assert "/dev/sda1 /mnt/boot" in text and "--esp-path=/boot" in text


def test_user_gets_the_uid_of_the_kept_home(tmp_path):
    """El script de verdad, con /home y las órdenes del sistema sustituidas."""
    import os
    import subprocess
    from isoinstall.backend.plan import USERADD_KEEP_HOME
    disk = old_distro()
    assert "useradd ana -G wheel" in plan_text(replace_distro(disk), disk)
    (tmp_path / "bin").mkdir()
    (tmp_path / "home" / "ana").mkdir(parents=True)
    (tmp_path / "home" / "pepe").mkdir()
    fakes = {"stat": 'shift 2; for d in "$@"; do case $d in *ana*) echo 1003;; *) echo 1000;; esac; done',
             "getent": "exit 2", "useradd": 'echo "$@"'}
    for name, body in fakes.items():
        (tmp_path / "bin" / name).write_text(f"#!/bin/sh\n{body}\n")
        (tmp_path / "bin" / name).chmod(0o755)
    script = USERADD_KEEP_HOME.replace("/home/", f"{tmp_path}/home/")
    env = {"PATH": f"{tmp_path}/bin:{os.environ['PATH']}"}

    def run(name):
        return subprocess.run(["sh", "-c", script, "useradd", name, "-c", "Ana B"], env=env, text=True,
                              capture_output=True, check=True, timeout=10).stdout.strip()
    assert run("ana") == "-m -u 1003 -c Ana B ana"
    assert run("eva") == "-m -u 1001 -c Ana B eva"            # 1000 es de la carpeta de pepe


def test_subvolume_list():
    from isoinstall.backend import subvol
    out = ("ID 256 gen 9 top level 5 path @\nID 257 gen 9 top level 5 path @home\n"
           "ID 300 gen 9 top level 256 path @/.snapshots/1/snapshot\n")
    calls = []

    def run(argv):
        calls.append(argv[0])
        return (1, "") if argv[0] == "findmnt" else (0, out if argv[0] == "btrfs" else "")
    names = subvol.list_subvolumes("/dev/sda3", run)
    assert names == ["@", "@home"] and calls == ["findmnt", "mount", "btrfs", "umount"]
    assert subvol.pick("/home", names) == "@home" and subvol.pick("/home", ["root", "home"]) == "home"
    assert subvol.pick("/", names) == ""


def test_label_rules():
    from isoinstall.backend.labels import label_error, normalize
    assert label_error("ext4", "Mis cosas") == "" and "espacios" in label_error("xfs", "Mis cosas")
    assert normalize("vfat", " efi ") == "EFI" and label_error("vfat", "AÑO") and label_error("ext4", "a/b")
