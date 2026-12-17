"""Encoger particiones que ya existen (solo su final): modelo, plan, lectura del mínimo y la
orden real de sfdisk sobre una imagen de disco."""

import json
import shutil
import subprocess

import pytest

from isoinstall.backend import partedit as pe
from isoinstall.backend import resize
from isoinstall.backend.config import DiskConfig, InstallConfig, ShrinkPartition
from isoinstall.backend.disk import PlanError
from isoinstall.backend.hardware import GIB, MIB, Hardware, Partition
from isoinstall.backend.plan import build_plan

from test_partedit import CATALOG, PROFILES, flat, install_cfg, windows_disk

NTFS_INFO = """ntfsresize v2022.10.3 (libntfs-3g)
Device name        : /dev/nvme0n1p2
Current volume size: 214748360192 bytes (214749 MB)
Space in use       : 45012 MB (21.0%)
Collecting resizing constraints ...
You might resize at 45011234816 bytes or 45012 MB (freeing 169737 MB).
Please make a test run using both the -n and -s options before real resizing!
"""


def win_region(disk, d):
    return next(r for r in pe.regions(disk, d) if r.path == "/dev/nvme0n1p2")


# --- modelo --------------------------------------------------------------------------------------


def test_shrink_moves_only_the_end_and_frees_space_behind():
    disk, d = windows_disk(), DiskConfig()
    r = win_region(disk, d)
    s = pe.shrink(disk, r, 120 * GIB, "ntfs", d)
    assert (s.start, s.number, s.filesystem) == (r.start, 2, "ntfs")
    assert s.end == r.start + 120 * GIB // 512 - 1 and s.old_end == r.end
    rs = pe.regions(disk, d)
    win = win_region(disk, d)
    assert win.shrink is s and win.size == 120 * GIB
    gap = rs[rs.index(win) + 1]
    assert gap.kind == "free" and gap.start > s.end
    assert any(c.startswith("encoger /dev/nvme0n1p2 (ntfs)") for c in pe.changes(d, [disk]))


def test_shrink_back_to_full_size_forgets_it():
    disk, d = windows_disk(), DiskConfig()
    pe.shrink(disk, win_region(disk, d), 120 * GIB, "ntfs", d)
    assert pe.shrink(disk, win_region(disk, d), 200 * GIB, "ntfs", d) is None
    assert d.shrink == []


def test_cannot_grow_back_over_a_new_partition():
    disk, d = windows_disk(), DiskConfig()
    pe.shrink(disk, win_region(disk, d), 120 * GIB, "ntfs", d)
    gap = next(r for r in pe.regions(disk, d) if r.kind == "free")
    pe.create(disk, gap, 0, "/", "btrfs", d)
    limit = pe.shrink_max_end(disk, win_region(disk, d), d)
    assert limit < d.create[0].start
    with pytest.raises(ValueError):
        pe.shrink(disk, win_region(disk, d), 150 * GIB, "ntfs", d)


def test_delete_wipe_and_reset_drop_the_shrink():
    for undo in (lambda disk, d: pe.remove(win_region(disk, d), d),
                 lambda disk, d: pe.wipe(disk, d), lambda disk, d: pe.reset(disk, d)):
        disk, d = windows_disk(), DiskConfig()
        pe.shrink(disk, win_region(disk, d), 120 * GIB, "ntfs", d)
        undo(disk, d)
        assert d.shrink == []


def test_shrink_survives_json():
    disk, d = windows_disk(), DiskConfig()
    pe.shrink(disk, win_region(disk, d), 120 * GIB, "ntfs", d)
    back = InstallConfig.from_dict(json.loads(install_cfg(d).to_json()))
    assert back.disk.shrink == d.shrink


# --- plan ----------------------------------------------------------------------------------------


def test_plan_shrinks_first_then_creates_in_the_freed_space():
    disk, d = windows_disk(), DiskConfig()
    pe.shrink(disk, win_region(disk, d), 120 * GIB, "ntfs", d)
    pe.suggest(disk, d, uefi=True, root_fs="btrfs", all_disks=[disk])
    s, new = d.shrink[0], d.create[0]
    text = flat(build_plan(install_cfg(d), Hardware(uefi=True, disks=[disk]), PROFILES, CATALOG))
    size = 120 * GIB
    order = [f"ntfsresize --no-progress-bar --no-action --size {size} /dev/nvme0n1p2",
             f"ntfsresize --no-progress-bar --size {size} /dev/nvme0n1p2 <<< 'y\\n'",
             f"sfdisk --wipe-partitions never -N 2 /dev/nvme0n1 <<< '{s.start},{size // 512}\\n'",
             f"sgdisk -n{new.number}:{new.start}:{new.end}",
             f"mkfs.btrfs -f -L root {new.path}"]
    pos = [text.index(o) for o in order]
    assert pos == sorted(pos)
    assert new.start > s.end


def test_plan_ext4_and_btrfs_commands():
    s = ShrinkPartition("/dev/sda", 3, "/dev/sda3", "ext4", 2048, 2048 + 10 * GIB // 512 - 1, 99999999)
    cmds = resize.shrink_cmds(s, 512)
    assert cmds[0].argv == ("e2fsck", "-f", "-p", "/dev/sda3") and cmds[0].ok_codes == (0, 1)
    assert cmds[1].argv == ("resize2fs", "/dev/sda3", f"{10 * GIB // 1024}K")
    s.filesystem = "btrfs"
    argv = [c.argv[:3] for c in resize.shrink_cmds(s, 512)]
    assert argv[:4] == [("btrfs", "check", "--readonly"), ("mount", "--mkdir", "/dev/sda3"),
                        ("btrfs", "filesystem", "resize"), ("umount", resize.MOUNT_DIR)]
    assert argv[4][0] == "sfdisk"


@pytest.mark.parametrize("change", ["fstype", "start", "grow", "deleted"])
def test_plan_rechecks_against_the_real_disk(change):
    disk, d = windows_disk(), DiskConfig()
    s = pe.shrink(disk, win_region(disk, d), 120 * GIB, "ntfs", d)
    pe.suggest(disk, d, uefi=True, root_fs="btrfs", all_disks=[disk])
    if change == "fstype":
        disk.partitions[1].fstype = "xfs"
    elif change == "start":
        s.start += 2048
    elif change == "grow":
        s.end = s.old_end + 10
    else:
        d.delete.append(s.path)
    with pytest.raises(PlanError):
        build_plan(install_cfg(d), Hardware(uefi=True, disks=[disk]), PROFILES, CATALOG)


# --- leer el mínimo ------------------------------------------------------------------------------


def fake_run(outputs):
    def run(argv):
        for key, value in outputs.items():
            if argv[0] == key:
                return value
        return 1, ""            # findmnt: no está montada
    return run


def test_probe_ntfs_adds_margin():
    part = Partition("/dev/nvme0n1p2", 2, 2048, 200 * GIB // 512, fstype="ntfs")
    info = resize.probe(part, 512, fake_run({"ntfsresize": (0, NTFS_INFO)}))
    assert info.ok and info.used == 45011234816
    assert info.minimum >= info.used + 4 * GIB and info.minimum % MIB == 0


@pytest.mark.parametrize("out, word", [
    ("The NTFS partition is hibernated. Windows must be resumed and turned off properly", "inicio rápido"),
    ("The disk contains an unclean file system (0, 0).\nMetadata kept in Windows cache", "inicio rápido"),
    ("Volume is scheduled for check.\nRun chkdsk /f and please try again", "chkdsk"),
])
def test_probe_ntfs_refuses_unsafe_windows(out, word):
    part = Partition("/dev/nvme0n1p2", 2, 2048, 200 * GIB // 512, fstype="ntfs")
    info = resize.probe(part, 512, fake_run({"ntfsresize": (1, out)}))
    assert not info.ok and word in info.why


def test_probe_refuses_mounted_full_and_unsupported():
    part = Partition("/dev/sda2", 2, 2048, 50 * GIB // 512, fstype="ext4")
    info = resize.probe(part, 512, fake_run({"findmnt": (0, "/run/media/ana/datos\n")}))
    assert not info.ok and "/run/media/ana/datos" in info.why
    full = resize.probe(part, 512, fake_run({
        "dumpe2fs": (0, "Block size:               4096\n"),
        "resize2fs": (0, f"Estimated minimum size of the filesystem: {49 * GIB // 4096}\n")}))
    assert not full.ok and "llena" in full.why
    for fs in ("xfs", "BitLocker", "crypto_LUKS", "vfat", ""):
        p = Partition("/dev/sda2", 2, 2048, 50 * GIB // 512, fstype=fs)
        assert not resize.probe(p, 512, fake_run({})).ok


def test_probe_btrfs_single_device_only():
    out = "Label: none\n\tTotal devices 1 FS bytes used 163840\n\tdevid    1 size 536870912 used 92274688 path /dev/x\n"
    assert resize.btrfs_needed_from(0, out) == 92274688
    with pytest.raises(resize.ProbeError):
        resize.btrfs_needed_from(0, out.replace("Total devices 1", "Total devices 2"))


# --- herramientas de verdad sobre ficheros imagen (sin root) -------------------------------------


@pytest.mark.skipif(not shutil.which("sfdisk"), reason="sin sfdisk")
def test_sfdisk_shrink_keeps_everything_but_the_size(tmp_path):
    img = tmp_path / "disk.img"
    img.write_bytes(b"")
    subprocess.run(["truncate", "-s", "1G", img], check=True)
    layout = ("label: gpt\nstart=2048, size=409600, type=EBD0A0A2-B9E5-4433-87C0-68B6B72699C7, "
              'name="Basic data", attrs="RequiredPartition"\n'
              "start=411648, size=20480, type=0FC63DAF-8483-4772-8E79-3D69D8477DE4\n")
    subprocess.run(["sfdisk", "-q", img], input=layout, text=True, check=True)
    before = json.loads(subprocess.run(["sfdisk", "-J", img], capture_output=True, text=True).stdout)
    s = ShrinkPartition(str(img), 1, f"{img}1", "ntfs", 2048, 2048 + 204800 - 1, 2048 + 409600 - 1)
    cmd = resize.shrink_cmds(s, 512)[-1]
    subprocess.run(cmd.argv, input=cmd.stdin, text=True, check=True, capture_output=True)
    after = json.loads(subprocess.run(["sfdisk", "-J", img], capture_output=True, text=True).stdout)
    b, a = before["partitiontable"]["partitions"], after["partitiontable"]["partitions"]
    assert a[0].pop("size") == 204800 and b[0].pop("size") == 409600
    assert a == b                                   # inicio, tipo, UUID, nombre, atributos


@pytest.mark.skipif(not (shutil.which("mkfs.ext4") and shutil.which("resize2fs")), reason="sin e2fsprogs")
def test_ext4_minimum_and_shrink_on_an_image(tmp_path):
    img = tmp_path / "fs.img"
    subprocess.run(["truncate", "-s", "256M", img], check=True)
    subprocess.run(["mkfs.ext4", "-q", "-F", img], check=True)
    (rc_d, dump), (rc_p, out) = [resize._run(a) for a in (["dumpe2fs", "-h", str(img)],
                                                          ["resize2fs", "-P", str(img)])]
    need = resize.ext4_needed_from(rc_d, dump, rc_p, out)
    assert 0 < need < 256 * MIB
    s = ShrinkPartition("/dev/x", 1, str(img), "ext4", 0, 128 * MIB // 512 - 1, 256 * MIB // 512 - 1)
    for cmd in resize.shrink_cmds(s, 512)[:-1]:     # sin el sfdisk: es una imagen sin tabla
        rc = subprocess.run(cmd.argv, capture_output=True).returncode
        assert rc in cmd.ok_codes, cmd.display()
    dump = resize._run(["dumpe2fs", "-h", str(img)])[1]
    field = {ln.split(":")[0]: ln.split()[-1] for ln in dump.splitlines() if ":" in ln}
    assert int(field["Block count"]) * int(field["Block size"]) == 128 * MIB
