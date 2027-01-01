import json

import pytest

from isoinstall.backend.actions import Cmd, WriteFile
from isoinstall.backend.catalog import load_catalog, parse_catalog
from isoinstall.backend.config import InstallConfig, PartitionAssignment, UserConfig
from isoinstall.backend.desktop import load_profiles
from isoinstall.backend.disk import PlanError
from isoinstall.backend.drivers import PciDevice, choose_drivers, nvidia_branch_for, parse_lspci
from isoinstall.backend.hardware import (ESP_GUID, GIB, Disk, Hardware, Partition, detect_disks,
                                         largest_gap, parse_lsblk, partition_path)
from isoinstall.backend.plan import build_plan
from isoinstall.backend.runner import Executor

PROFILES = load_profiles()
CATALOG = load_catalog()


def hw(uefi=True, disks=None):
    return Hardware(uefi=uefi, cpu_vendor="amd", gpus=["nvidia"], virtual_machine="",
                    pci=[PciDevice("0300", "10de", "2684")],
                    disks=disks or [Disk("/dev/nvme0n1", 500 * GIB, table="gpt",
                                         largest_free=(2048, 500 * GIB // 512 - 4096))])


def cfg(**kw):
    c = InstallConfig(hostname="caja", distro_id="midistro", distro_name="Mi Distro",
                      user=UserConfig(username="ana", password="secreto"))
    c.disk.device = "/dev/nvme0n1"
    for k, v in kw.items():
        setattr(c, k, v)
    return c


def argvs(plan):
    return [a.argv for s in plan.steps for a in s.actions if isinstance(a, Cmd)]


def flat(plan):
    return "\n".join(a.display() for s in plan.steps for a in s.actions)


def test_partition_path():
    assert partition_path("/dev/sda", 2) == "/dev/sda2"
    assert partition_path("/dev/nvme0n1", 2) == "/dev/nvme0n1p2"


def test_auto_btrfs_uefi_grub_snapshots():
    plan = build_plan(cfg(), hw(), PROFILES, CATALOG)
    text = flat(plan)
    assert "sgdisk --zap-all /dev/nvme0n1" in text
    assert "mkfs.fat -F 32 -n EFI /dev/nvme0n1p1" in text
    assert "mkfs.btrfs -f -L midistro /dev/nvme0n1p2" in text
    assert "subvol=@snapshots /dev/nvme0n1p2 /mnt/.snapshots" in text
    assert "--efi-directory=/efi" in text and "--bootloader-id=midistro" in text
    assert "--removable" in text
    for pkg in ("snapper", "grub-btrfs", "nvidia-open", "amd-ucode", "plasma-meta", "brave-bin"):
        assert pkg in plan.packages
    assert "plasmalogin" in plan.services and "grub-btrfsd" in plan.services
    # la raíz se monta antes que los demás subvolúmenes
    mounts = [a for a in argvs(plan) if a[0] == "mount" and "subvol=" in " ".join(a)]
    assert mounts[0][-1] == "/mnt"


def test_password_never_in_display():
    plan = build_plan(cfg(), hw(), PROFILES, CATALOG)
    assert "secreto" not in flat(plan)
    chp = [a for s in plan.steps for a in s.actions if isinstance(a, Cmd) and "chpasswd" in a.argv]
    assert chp[0].stdin == "ana:secreto\n" and chp[0].secret_stdin


def test_auto_ext4_bios():
    c = cfg()
    c.disk.filesystem, c.disk.snapshots = "ext4", False
    plan = build_plan(c, hw(uefi=False), PROFILES, CATALOG)
    text = flat(plan)
    assert "-t1:ef02" in text and "mkfs.ext4" in text
    assert "grub-install --target=i386-pc /dev/nvme0n1" in text
    assert "snapper" not in plan.packages and "efibootmgr" not in plan.packages


def test_systemd_boot_entry_uses_partuuid():
    c = cfg(bootloader="systemd-boot")
    c.disk.snapshots = False
    plan = build_plan(c, hw(), PROFILES, CATALOG)
    entry = next(a for s in plan.steps for a in s.actions
                 if isinstance(a, WriteFile) and a.path == "/boot/loader/entries/midistro.conf")
    assert f"root=PARTUUID={plan.layout.root_partuuid}" in entry.content
    assert "rootflags=subvol=@" in entry.content
    assert f"-u2:{plan.layout.root_partuuid}" in flat(plan)


def test_validation_errors():
    with pytest.raises(PlanError):
        build_plan(cfg(bootloader="systemd-boot"), hw(), PROFILES, CATALOG)  # snapshots + sd-boot
    c = cfg()
    c.user.username = "Ana Pérez"
    with pytest.raises(PlanError):
        build_plan(c, hw(), PROFILES, CATALOG)


def windows_disk():
    parts = [Partition("/dev/sda1", 1, 2048, 204800, ESP_GUID, "aaaa"),
             Partition("/dev/sda2", 2, 206848, 32768, "e3c9e316-0b5c-4db8-817d-f92df00215ae"),
             Partition("/dev/sda3", 3, 239616, 200 * GIB // 512, "ebd0a0a2-b9e5-4433-87c0-68b6b72699c7",
                       fstype="ntfs")]
    last = 1000 * GIB // 512 - 34
    return Disk("/dev/sda", 1000 * GIB, table="gpt", partitions=parts,
                largest_free=largest_gap(parts, 2048, last))


def test_alongside_reuses_esp_and_keeps_windows():
    c = cfg()
    c.disk.mode, c.disk.device = "alongside", "/dev/sda"
    plan = build_plan(c, hw(disks=[windows_disk()]), PROFILES, CATALOG)
    text = flat(plan)
    assert "--zap-all" not in text and "mkfs.fat" not in text
    assert "-n4:" in text and plan.layout.root == "/dev/sda4"
    assert "mount --mkdir -o fmask=0077,dmask=0077 /dev/sda1 /mnt/efi" in text
    assert "--removable" not in text
    assert "os-prober" in plan.packages and "GRUB_DISABLE_OS_PROBER=false" in text


def test_alongside_needs_space():
    d = windows_disk()
    d.largest_free = (d.largest_free[0], 10 * GIB // 512)
    c = cfg()
    c.disk.mode, c.disk.device = "alongside", "/dev/sda"
    with pytest.raises(PlanError, match="espacio"):
        build_plan(c, hw(disks=[d]), PROFILES, CATALOG)


def test_manual():
    d = windows_disk()
    d.partitions.append(Partition("/dev/sda4", 4, 500000000, 100 * GIB // 512, partuuid="bbbb"))
    d.partitions.append(Partition("/dev/sda5", 5, 800000000, 8 * GIB // 512))
    c = cfg()
    c.disk.mode = "manual"
    c.disk.partitions = [PartitionAssignment("/dev/sda4", "/", True, "btrfs"),
                         PartitionAssignment("/dev/sda1", "/efi", False, "vfat"),
                         PartitionAssignment("/dev/sda5", "swap", True, "swap")]
    plan = build_plan(c, hw(disks=[d]), PROFILES, CATALOG)
    text = flat(plan)
    assert "mkfs.btrfs -f -L root /dev/sda4" in text and "mkswap -L swap /dev/sda5" in text
    assert "mkfs.fat" not in text and "swapon /dev/sda5" in text


def test_catalog_selection_and_multilib():
    c = cfg(software=["steam", "docker"])
    plan = build_plan(c, hw(), PROFILES, CATALOG)
    assert "steam" in plan.packages and "brave-bin" not in plan.packages
    assert "lib32-nvidia-utils" in plan.packages
    assert "docker" in plan.services
    assert "/etc/pacman.conf" in flat(plan) and "multilib" in flat(plan)


def test_catalog_defaults_and_duplicates():
    assert "brave" in CATALOG.defaults() and "steam" not in CATALOG.defaults()
    assert "brave-bin" in CATALOG.aur_packages()
    with pytest.raises(ValueError):
        parse_catalog({"category": [{"id": "a", "item": [{"id": "x"}, {"id": "x"}]}]})


def test_profile_extends(tmp_path):
    (tmp_path / "base.toml").write_text('name="Base"\npackages=["a","b"]\nservices=["s"]\n')
    (tmp_path / "mio.toml").write_text('extends="base"\nname="Mío"\npackages=["c"]\nremove_packages=["a"]\n')
    p = load_profiles([tmp_path])["mio"]
    assert p.packages == ["b", "c"] and p.services == ["s"] and p.name == "Mío"


def test_json_roundtrip_hides_passwords():
    c = cfg()
    c.disk.mode = "manual"
    c.disk.partitions = [PartitionAssignment("/dev/sda4", "/", True, "ext4")]
    data = json.loads(c.to_json())
    assert data["user"]["password"] == ""
    back = InstallConfig.from_dict(data)
    assert back.disk.partitions[0].path == "/dev/sda4" and back.user.username == "ana"


def test_parse_lsblk_excludes_live_and_finds_gap():
    lsblk = json.dumps({"blockdevices": [
        {"path": "/dev/sda", "size": 100 * GIB, "type": "disk", "model": "SSD", "rm": False, "ro": False,
         "children": [{"path": "/dev/sda1", "fstype": "vfat"}]},
        {"path": "/dev/sdb", "size": 16 * GIB, "type": "disk", "rm": True, "ro": False},
        {"path": "/dev/loop0", "size": 1, "type": "loop"}]})
    sf = json.dumps({"partitiontable": {"label": "gpt", "sectorsize": 512, "firstlba": 2048,
                                        "lastlba": 100 * GIB // 512 - 34, "partitions": [
                                            {"node": "/dev/sda1", "start": 2048, "size": 2097152,
                                             "type": ESP_GUID.upper(), "uuid": "X"}]}})
    disks = parse_lsblk(lsblk, exclude={"/dev/sdb"}, sfdisk=lambda p: sf)
    assert [d.path for d in disks] == ["/dev/sda"]
    d = disks[0]
    assert d.esp.path == "/dev/sda1" and d.largest_free[0] == 2048 + 2097152
    assert d.next_partition_number() == 2


def test_parse_lsblk_flat_keeps_fstype_and_label():
    """Sin --tree, lsblk -J devuelve las particiones sueltas (sin «children»)."""
    lsblk = json.dumps({"blockdevices": [
        {"path": "/dev/nvme0n1", "size": 500 * GIB, "type": "disk", "model": "SSD", "rm": False, "ro": False},
        {"path": "/dev/nvme0n1p1", "size": 1 * GIB, "type": "part", "fstype": "vfat", "label": "EFI"},
        {"path": "/dev/nvme0n1p4", "size": 300 * GIB, "type": "part", "fstype": "btrfs",
         "label": "home", "mountpoint": "/home"},
        {"path": "/dev/sda1", "size": 10 * GIB, "type": "part", "fstype": "ext4"}]})
    sf = json.dumps({"partitiontable": {"label": "gpt", "sectorsize": 512, "firstlba": 2048,
                                        "lastlba": 500 * GIB // 512 - 34, "partitions": [
                                            {"node": "/dev/nvme0n1p1", "start": 2048, "size": 2097152},
                                            {"node": "/dev/nvme0n1p4", "start": 2101248,
                                             "size": 300 * GIB // 512}]}})
    disks = parse_lsblk(lsblk, exclude=set(), sfdisk=lambda p: sf)
    parts = {p.path: p for p in disks[0].partitions}
    assert parts["/dev/nvme0n1p4"].fstype == "btrfs"
    assert parts["/dev/nvme0n1p4"].label == "home" and parts["/dev/nvme0n1p4"].mountpoint == "/home"
    assert parts["/dev/nvme0n1p1"].fstype == "vfat"


def test_detect_disks_uses_lsblk_tree(monkeypatch):
    calls = []

    def fake(*argv):
        calls.append(argv)
        if argv[0] == "lsblk":
            return json.dumps({"blockdevices": [{"path": "/dev/sda", "size": 100 * GIB,
                                                 "type": "disk", "children": []}]})
        return json.dumps({"partitiontable": {"label": "gpt", "sectorsize": 512,
                                              "partitions": []}})
    monkeypatch.setattr("isoinstall.backend.hardware._run", fake)
    monkeypatch.setattr("isoinstall.backend.hardware._live_medium_disks", lambda: set())
    assert [d.path for d in detect_disks()] == ["/dev/sda"]
    assert "--tree" in calls[0]


def test_dry_run_executor(tmp_path):
    plan = build_plan(cfg(), hw(), PROFILES, CATALOG)
    events = []
    Executor(events.append, dry_run=True, log_path=tmp_path / "log").run(plan.steps)
    assert events[-1].kind == "finished"
    assert "secreto" not in (tmp_path / "log").read_text()


def test_executor_real_commands(tmp_path):
    from isoinstall.backend.actions import Step
    target = str(tmp_path / "root")
    steps = [Step("t", "Prueba").add(
        WriteFile("/etc/x/hello", "hola\n", mode=0o600),
        Cmd("echo", "fstab-line", stdout_to="/etc/fstab"),
        Cmd("cat", stdin="pw\n", secret_stdin=True),
        Cmd("false", check=False))]
    lines = []
    Executor(lambda e: lines.append(e), log_path=tmp_path / "log", target=target).run(steps)
    assert (tmp_path / "root/etc/x/hello").read_text() == "hola\n"
    assert (tmp_path / "root/etc/fstab").read_text() == "fstab-line\n"
    from isoinstall.backend.runner import StepFailed
    with pytest.raises(StepFailed):
        Executor(log_path=tmp_path / "log", target=target).run([Step("f", "F").add(Cmd("false"))])


def test_nvidia_branches():
    assert nvidia_branch_for("2684") == "open"      # RTX 4090
    assert nvidia_branch_for("1f08") == "open"      # RTX 2060
    assert nvidia_branch_for("1b80") == "580xx"     # GTX 1080
    assert nvidia_branch_for("13c2") == "580xx"     # GTX 970
    assert nvidia_branch_for("1184") == "470xx"     # GTX 770
    assert nvidia_branch_for("0dc4") == "nouveau"   # GTS 450 (Fermi)


def test_nvidia_kernel_params_and_kms_hook():
    plan = build_plan(cfg(), hw(), PROFILES, CATALOG)
    text = flat(plan)
    assert "nvidia-drm.modeset=1" in text and "s/ kms//" in text
    assert "nvidia-suspend" in plan.services


def test_hybrid_laptop_broadcom():
    pci = parse_lspci('00:02.0 "0300" "8086" "9bc4"\n01:00.0 "0302" "10de" "1f99"\n'
                      '02:00.0 "0280" "14e4" "43b1"')
    d = choose_drivers(pci, "intel", laptop=True, multilib=False)
    for pkg in ("vulkan-intel", "nvidia-open", "nvidia-prime", "broadcom-wl-dkms",
                "thermald", "xf86-input-libinput", "sof-firmware"):
        assert pkg in d.packages
    assert "lib32-nvidia-utils" not in d.packages


def test_brave_is_default_browser():
    plan = build_plan(cfg(), hw(), PROFILES, CATALOG)
    mime = next(a for s in plan.steps for a in s.actions
                if isinstance(a, WriteFile) and a.path == "/etc/xdg/mimeapps.list")
    assert "x-scheme-handler/https=brave-browser.desktop" in mime.content


def test_yay_only_when_something_comes_from_aur():
    # De serie va Brave (AUR) → yay para poder actualizarlo
    assert "yay-bin" in build_plan(cfg(), hw(), PROFILES, CATALOG).packages
    # Sin nada de AUR (sin Brave y con una NVIDIA moderna) → ni yay ni paru
    plan = build_plan(cfg(software=["libreoffice"]), hw(), PROFILES, CATALOG)
    assert "yay-bin" not in plan.packages and not any("paru" in p for p in plan.packages)
    # Una GTX 1060 necesita el 580xx de AUR → yay vuelve
    old = hw()
    old.pci = [PciDevice("0300", "10de", "1c03")]
    assert "yay-bin" in build_plan(cfg(software=[]), old, PROFILES, CATALOG).packages


def test_default_software_and_starship():
    plan = build_plan(cfg(), hw(), PROFILES, CATALOG)
    for pkg in ("nmap", "etherape", "nano"):              # en el catálogo, pero desmarcados
        assert pkg not in plan.packages, pkg
    for pkg in ("discord", "telegram-desktop", "keepassxc", "fastfetch", "neovim", "curl",
                "qbittorrent", "brave-bin", "firewalld", "starship", "dolphin", "plasma-meta",
                "krita", "gparted", "xorg-xhost", "vlc", "vlc-plugins-all"):
        assert pkg in plan.packages, pkg
    assert "libreoffice-fresh" not in plan.packages and "ufw" not in plan.packages
    assert "firewalld" in plan.services
    writes = {a.path: a for s in plan.steps for a in s.actions if isinstance(a, WriteFile)}
    assert "starship init bash" in writes["/etc/bash.bashrc"].content and writes["/etc/bash.bashrc"].append
    assert "/etc/zsh/zshrc" not in writes          # bash por defecto: no se toca zsh


def test_zram_by_default_with_tuned_sysctl():
    text = flat(build_plan(cfg(), hw(), PROFILES, CATALOG))
    assert "zram-generator.conf" in text and "99-vm-zram-parameters.conf" in text
    c = cfg()
    c.disk.swap = "none"
    assert "99-vm-zram-parameters.conf" not in flat(build_plan(c, hw(), PROFILES, CATALOG))


def test_mirrors_ranked_by_speed_with_and_without_country():
    """Siempre se miden los mirrors al instalar (antes, sin país no se medía nada)."""
    from isoinstall.backend.plan import mirror_args, reflector_conf
    spain = mirror_args("Spain")
    assert spain[:2] == ["--country", "Spain"] and "--fastest" in spain and "--threads" in spain
    world = mirror_args("")
    assert "--country" not in world and "--fastest" in world
    assert '--country "Spain"' in reflector_conf("Spain") and "--country" not in reflector_conf("")


def test_mirrors_fall_back_to_world_and_tune_parallel(tmp_path, monkeypatch):
    """Paraguay tiene un solo mirror: se miden también los del mundo (primero), la velocidad
    decide las descargas en paralelo y el sistema instalado hereda todo."""
    from isoinstall.backend import mirrors as m
    world = "".join(f"Server = https://w{i}.example/archlinux/$repo/os/$arch\n" for i in range(10))
    py = "Server = https://py.example/archlinux/$repo/os/$arch\n"
    monkeypatch.setattr(m, "_reflector", lambda country: py if country else world)
    monkeypatch.setattr(m, "_speed", lambda server: 9_000_000 if "w0." in server else 1)
    monkeypatch.setattr(m, "_aggregate", lambda mirrors, n: None)   # sin rampa: tabla por velocidad
    for name in ("LIVE_MIRRORLIST", "LIVE_PACMAN_CONF", "STATE"):
        monkeypatch.setattr(m, name, tmp_path / name)
    m.LIVE_PACMAN_CONF.write_text("[options]\n#Color\nParallelDownloads = 5\n")
    m.live("PY")
    listed = m.servers(m.LIVE_MIRRORLIST.read_text())
    assert listed[0].startswith("https://w0.") and listed[-1].startswith("https://py.")
    live_conf = m.LIVE_PACMAN_CONF.read_text()
    assert "ParallelDownloads = 8" in live_conf and "\nColor\n" in live_conf and "ILoveCandy" in live_conf

    root = tmp_path / "mnt"
    (root / "etc/xdg/reflector").mkdir(parents=True)
    (root / "etc/pacman.conf").write_text("[options]\n#Color\n#ParallelDownloads = 5\n\n[core]\n")
    (root / "etc/xdg/reflector/reflector.conf").write_text('--save x\n--country "PY"\n--fastest 10\n')
    m.target(root)
    conf = (root / "etc/pacman.conf").read_text()
    assert conf.count("ParallelDownloads = 8") == 1 and conf.count("ILoveCandy") == 1
    assert conf.index("ILoveCandy") < conf.index("[core]")
    assert "--country" not in (root / "etc/xdg/reflector/reflector.conf").read_text()


def test_parallel_downloads_by_speed():
    from isoinstall.backend.mirrors import parallel_for
    assert [parallel_for(s) for s in (None, 500_000, 3e6, 10e6, 50e6)] == [5, 3, 5, 8, 10]


def test_plasma_dark_by_default():
    """Plasma instalado con Breeze Dark para todos (lo aplica startplasma); otros escritorios, nada."""
    from isoinstall.backend.actions import WriteFile
    c = cfg()
    c.desktop = "plasma"
    files = {a.path: a.content for s in build_plan(c, hw(), PROFILES, CATALOG).steps
             for a in s.actions if isinstance(a, WriteFile)}
    assert files["/etc/xdg/kdeglobals"] == "[KDE]\nLookAndFeelPackage=org.kde.breezedark.desktop\n"
    c.desktop = "xfce"
    assert "/etc/xdg/kdeglobals" not in flat(build_plan(c, hw(), PROFILES, CATALOG))


# --- instalación más rápida ----------------------------------------------------------------------


@pytest.mark.parametrize("kernel, module", [("linux", "nvidia-open"), ("linux-lts", "nvidia-open-lts"),
                                            ("linux-zen", "nvidia-open-dkms")])
def test_nvidia_prebuilt_module_and_headers_only_with_dkms(kernel, module):
    plan = build_plan(cfg(kernel=kernel), hw(), PROFILES, CATALOG)
    assert module in plan.packages and plan.packages.count(module) == 1
    dkms = module.endswith("-dkms")
    assert (f"{kernel}-headers" in plan.packages) == dkms


def test_no_headers_without_dkms_and_initramfs_made_once():
    amd = Hardware(uefi=True, cpu_vendor="amd", pci=[PciDevice("0300", "1002", "73bf")],
                   disks=hw().disks)
    plan = build_plan(cfg(), amd, PROFILES, CATALOG)
    assert "linux-headers" not in plan.packages
    assert ("arch-chroot", "/mnt", "mkinitcpio", "-P") not in argvs(plan)   # ya lo hizo pacstrap
    nvidia = build_plan(cfg(), hw(), PROFILES, CATALOG)                       # quita el hook kms
    assert argvs(nvidia).count(("arch-chroot", "/mnt", "mkinitcpio", "-P")) == 1


def test_vconsole_is_written_before_pacstrap_and_cache_is_emptied():
    plan = build_plan(cfg(), hw(), PROFILES, CATALOG)
    text = flat(plan)
    assert text.index("escribir /mnt/etc/vconsole.conf") < text.index("pacstrap -K /mnt")
    assert text.count("/mnt/etc/vconsole.conf") == 1
    finish = next(s for s in plan.steps if s.key == "finish")
    assert finish.actions[0].argv[:2] == ("find", "/mnt/var/cache/pacman/pkg")


def test_mirrors_reuse_a_fresh_measurement_for_the_same_country(tmp_path, monkeypatch):
    from isoinstall.backend import mirrors
    monkeypatch.setattr(mirrors, "STATE", tmp_path / "state.json")
    monkeypatch.setattr(mirrors, "LOCK", tmp_path / "lock")
    calls = []
    monkeypatch.setattr(mirrors, "_measure", lambda c: calls.append(c) or 0)
    mirrors.live("Spain", reuse=True)                          # sin medición previa: mide
    assert calls == ["Spain"]
    (tmp_path / "state.json").write_text(json.dumps({"country": "Spain", "time": __import__("time").time(),
                                                     "parallel": 8, "scope": "country"}))
    mirrors.live("Spain", reuse=True)                          # reciente y del mismo país: no
    mirrors.live("France", reuse=True)                         # otro país: sí
    mirrors.live("Spain")                                      # sin --reuse: siempre
    assert calls == ["Spain", "France", "Spain"]
    assert not mirrors.fresh_state("Spain", now=__import__("time").time() + mirrors.REUSE_SECONDS + 1)


def test_prepare_step_reuses_the_background_measurement():
    plan = build_plan(cfg(mirror_country="Spain"), hw(), PROFILES, CATALOG)
    assert ("python3", "-m", "isoinstall.backend.mirrors", "live", "--reuse", "Spain") in argvs(plan)


def test_ramp_stops_when_the_line_saturates():
    """Se suben las conexiones mientras la velocidad total gane un 15 %; luego se para."""
    from isoinstall.backend.mirrors import choose_workers
    line = {4: 30e6, 8: 50e6, 16: 52e6, 24: 53e6}          # se satura entre 8 y 16
    assert choose_workers(line.get, 10e6) == 8
    assert choose_workers(lambda n: 10.5e6, 10e6) == 3      # ya saturada con una: el mínimo
    assert choose_workers(lambda n: n * 5e6, 5e6) == 24     # no se satura: el máximo de la rampa
    assert choose_workers(lambda n: None, None) is None     # sin red: no se decide nada
    assert choose_workers({4: 20e6, 8: None}.get, None) == 4


def test_ramp_result_drives_pacman_with_a_cap(tmp_path, monkeypatch):
    from isoinstall.backend import mirrors as m
    world = "".join(f"Server = https://w{i}.example/archlinux/$repo/os/$arch\n" for i in range(10))
    monkeypatch.setattr(m, "_reflector", lambda country: world)
    monkeypatch.setattr(m, "_speed", lambda server: 10e6)
    monkeypatch.setattr(m, "_aggregate", lambda mirrors, n: n * 10e6 if n <= 16 else 160e6)
    for name in ("LIVE_MIRRORLIST", "LIVE_PACMAN_CONF", "STATE"):
        monkeypatch.setattr(m, name, tmp_path / name)
    m.LIVE_PACMAN_CONF.write_text("[options]\n")
    m.live("")
    state = json.loads(m.STATE.read_text())
    assert state["workers"] == 16 and state["parallel"] == 10
    assert "ParallelDownloads = 10" in m.LIVE_PACMAN_CONF.read_text()


def test_fetcher_spreads_over_mirrors_and_falls_back(tmp_path):
    """Cada conexión empieza por su mirror; si uno falla (404, sha256…), se prueba otro; y si
    fallan todos, el paquete se deja para pacstrap."""
    from isoinstall.backend.mirrors import _Fetcher
    mirrors = ["https://a.example/$repo/os/$arch", "https://b.example/$repo/os/$arch"]
    got = []

    def download(url, dest, sha):
        if "b.example" in url or "roto" in url:
            raise OSError("404")
        got.append(url)
        return 100

    f = _Fetcher(mirrors, tmp_path, "x86_64", download)
    jobs = [("core", f"p{i}.pkg.tar.zst", "x", 100) for i in range(6)] + [("extra", "roto.pkg", "x", 1)]
    f.run(jobs, 4)
    assert f.done_files == 6 and f.failed == ["roto.pkg"]
    assert all(u.startswith("https://a.example/") for u in got)
    assert "https://a.example/core/os/x86_64/p0.pkg.tar.zst" in got
    assert f.per_mirror == [600, 0]


def test_fetch_runs_right_before_pacstrap():
    plan = build_plan(cfg(), hw(), PROFILES, CATALOG)
    step = next(s for s in plan.steps if s.key == "pacstrap")
    argv = [a.argv for a in step.actions if hasattr(a, "argv")]
    assert argv[0][:4] == ("python3", "-m", "isoinstall.backend.mirrors", "fetch")
    assert argv[0][4:] == argv[1][3:] and argv[1][:2] == ("pacstrap", "-K")


def test_plan_python_modules_are_found_like_on_the_iso(tmp_path, monkeypatch):
    """En la ISO el paquete está en /usr/lib/isoinstall y solo el lanzador lo pone en sys.path:
    los `python3 -m isoinstall.…` del plan fallaban con ModuleNotFoundError (y no se medían
    los mirrors ni se bajaba nada en paralelo)."""
    from isoinstall.backend.actions import Step
    from isoinstall.backend.runner import Executor
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PYTHONPATH", raising=False)
    lines = []
    ex = Executor(on_event=lambda e: lines.append(e.text) if e.kind == "line" else None,
                  log_path=tmp_path / "log")
    ex.run([Step("x", "x").add(Cmd("python3", "-c", "import isoinstall.backend.mirrors; print('ok')"))])
    assert lines == ["ok"]


def test_dependency_launchers_are_hidden():
    """Las herramientas de Qt, Vulkan, V4L2… que arrastra Plasma no salen en el menú."""
    plan = build_plan(cfg(), hw(), PROFILES, CATALOG)
    writes = {a.path: a.content for s in plan.steps for a in s.actions if isinstance(a, WriteFile)}
    designer = writes["/usr/local/share/applications/designer.desktop"]
    assert designer.startswith("[Desktop Entry]\n") and "NoDisplay=true" in designer
    assert "/usr/local/share/applications/qv4l2.desktop" in writes
    # Sin escritorio no hay menú que limpiar.
    plain = build_plan(cfg(desktop="none"), hw(), PROFILES, CATALOG)
    assert not any(a.path.startswith("/usr/local/share/applications/")
                   for s in plain.steps for a in s.actions if isinstance(a, WriteFile))


def test_flatpak_variants_and_flathub():
    cat = parse_catalog({"category": [{"id": "b", "name": "Navegadores", "item": [
        {"id": "brave", "packages": ["brave-bin"], "aur": True, "group": "brave", "default": True},
        {"id": "brave-flatpak", "packages": [], "flatpak": ["com.brave.Browser"], "group": "brave",
         "mime_defaults": {"text/html": "com.brave.Browser.desktop"}},
        {"id": "flatpak", "packages": ["flatpak"]}]}]})
    assert cat.item("brave-flatpak").packages == []                 # de Flathub: sin paquetes
    assert cat.same_group("brave") == ["brave-flatpak"]
    assert cat.exclusive(["brave-flatpak", "brave", "flatpak"]) == ["brave-flatpak", "flatpak"]

    plan = build_plan(cfg(software=["brave-flatpak", "brave"]), hw(), PROFILES, cat)
    assert "flatpak" in plan.packages and "brave-bin" not in plan.packages   # solo una variante
    writes = {a.path: a for s in plan.steps for a in s.actions if isinstance(a, WriteFile)}
    script = writes["/usr/local/lib/isoinstall/flatpak-apps.sh"]
    assert script.mode == 0o755
    assert "remote-add --if-not-exists flathub https://dl.flathub.org/repo/flathub.flatpakrepo" in script.content
    assert "com.brave.Browser org.gtk.Gtk3theme.Breeze" in script.content
    assert "text/html=com.brave.Browser.desktop" in writes["/etc/xdg/mimeapps.list"].content
    assert ("arch-chroot", "/mnt", "systemctl", "enable", "isoinstall-flatpak-apps.service") in argvs(plan)

    # Solo «Flatpak», sin apps: igualmente se añade Flathub (sin instalar nada).
    only = build_plan(cfg(software=["flatpak"]), hw(), PROFILES, cat)
    script = next(a for s in only.steps for a in s.actions
                  if isinstance(a, WriteFile) and a.path.endswith("flatpak-apps.sh"))
    assert "remote-add" in script.content and "flatpak install" not in script.content
    # Sin Flatpak, nada de Flathub.
    none = build_plan(cfg(software=["brave"]), hw(), PROFILES, cat)
    assert not any("flatpak" in a.display() for s in none.steps for a in s.actions)


def test_starship_prompt_of_the_distro():
    """Con Starship, el prompt de serie es el de la distro (una línea), salvo el propio del usuario."""
    plan = build_plan(cfg(software=["starship"]), hw(), PROFILES, CATALOG)
    writes = {a.path: a.content for s in plan.steps for a in s.actions if isinstance(a, WriteFile)}
    assert "add_newline = false" in writes["/etc/starship.toml"]
    bashrc = writes["/etc/bash.bashrc"]
    assert ('[ -f "$HOME/.config/starship.toml" ] || export STARSHIP_CONFIG=/etc/starship.toml'
            in bashrc) and bashrc.index("STARSHIP_CONFIG") < bashrc.index("starship init bash")
    plain = build_plan(cfg(software=[]), hw(), PROFILES, CATALOG)
    assert not any(isinstance(a, WriteFile) and a.path == "/etc/starship.toml"
                   for s in plain.steps for a in s.actions)


def test_remote_repo_in_installed_system():
    repo = {"name": "zebus3d", "url": "https://example.org/x86_64", "key": "CLAVE", "fingerprint": "ABCD"}
    plan = build_plan(cfg(remote_repo=repo), hw(), PROFILES, CATALOG)
    cmds = argvs(plan)
    assert ("arch-chroot", "/mnt", "pacman-key", "--lsign-key", "ABCD") in cmds
    writes = [a for s in plan.steps for a in s.actions if isinstance(a, WriteFile)]
    conf = [w for w in writes if w.path == "/etc/pacman.conf"]
    assert conf and conf[0].append and "[zebus3d]" in conf[0].content
    assert "Server = https://example.org/x86_64" in conf[0].content
    assert not [a for a in argvs(build_plan(cfg(), hw(), PROFILES, CATALOG)) if "pacman-key" in a]


def test_fastfetch_sin_colores_y_starship_en_arch():
    plan = build_plan(cfg(), hw(), PROFILES, CATALOG)
    files = {a.path: a for s in plan.steps for a in s.actions if isinstance(a, WriteFile)}
    assert files["/etc/bash.bashrc"].append
    ff = files["/etc/xdg/fastfetch/config.jsonc"].content
    assert '//"colors"' in ff and '"memory"' in ff
