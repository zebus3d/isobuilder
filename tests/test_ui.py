"""Recorre el asistente completo con el piloto de Textual, en modo demo (nada real)."""

import pytest
from textual.widgets import Checkbox, Input, RadioButton, Select

from isoinstall.app import IsoInstallApp, demo_hardware, initial_config
from isoinstall.backend.catalog import load_catalog
from isoinstall.screens.install import InstallScreen

SIZE = (130, 45)


def make_app():
    cfg = initial_config({"distro_name": "Mi Distro", "distro_id": "midistro"})
    return IsoInstallApp(cfg, demo_hardware(), load_catalog(), dry_run=True, project={})


async def goto_next(pilot):
    await pilot.press("alt+c")
    await pilot.pause()


@pytest.mark.parametrize("mode", ["auto", "alongside"])
async def test_full_wizard_dry_run(mode, tmp_path, monkeypatch):
    monkeypatch.setattr("isoinstall.screens.network.sysdata.online", lambda *a, **k: True)
    monkeypatch.setattr("isoinstall.backend.runner.LOG_PATH", tmp_path / "log")
    app = make_app()
    async with app.run_test(size=SIZE) as pilot:
        for _ in range(3):                       # bienvenida, región, red
            await goto_next(pilot)
        assert app.index == 3                    # disco
        for btn in app.query("#disk-mode RadioButton").results(RadioButton):
            btn.value = btn.name == mode
        app.query_one("#disk-device", Select).value = "/dev/sda" if mode == "auto" else "/dev/nvme0n1"
        await pilot.pause()
        await goto_next(pilot)                   # → sistema
        assert app.index == 4, app.cfg.disk
        await goto_next(pilot)                   # → escritorio
        await goto_next(pilot)                   # → software
        await goto_next(pilot)                   # → usuarios
        assert app.index == 7
        app.query_one("#username", Input).value = "ana"
        app.query_one("#pass1", Input).value = "x"
        app.query_one("#pass2", Input).value = "x"
        await goto_next(pilot)                   # → resumen
        assert app.index == 8
        label = str(app.query_one("#confirm", Checkbox).label)
        assert ("Crucial MX500" in label) == (mode == "auto"), label
        await goto_next(pilot)                   # sin confirmar: no avanza
        assert not isinstance(app.screen, InstallScreen)
        app.query_one("#confirm", Checkbox).value = True
        await goto_next(pilot)
        assert isinstance(app.screen, InstallScreen)
        await app.workers.wait_for_complete()
        await pilot.pause()
        text = "\n".join(app.screen.log_lines)
        assert "pacstrap -K /mnt" in text and "brave-bin" in text
        assert "nvidia-open " in text and "nvidia-prime" in text
        assert app.screen.query_one("#install-result").display
        app.save_screenshot(str(tmp_path / f"install-{mode}.svg"))


async def test_users_validation():
    app = make_app()
    async with app.run_test(size=SIZE) as pilot:
        app._go(7)
        await pilot.pause()
        app.query_one("#username", Input).value = "ana"
        app.query_one("#pass1", Input).value = "a"
        app.query_one("#pass2", Input).value = "b"
        await goto_next(pilot)
        assert app.index == 7  # contraseñas distintas


async def test_partition_editor_autofill_and_dialog():
    from textual.widgets import DataTable, Select
    from isoinstall.screens.partedit import PartitionDialog, PartitionEditor
    app = make_app()
    async with app.run_test(size=SIZE) as pilot:
        app._go(3)
        await pilot.pause()
        for b in app.query(RadioButton):
            if b.name == "manual":
                b.value = True
        await pilot.pause()
        ed = app.query_one(PartitionEditor)
        ed.query_one("#pe-disk", Select).value = "/dev/nvme0n1"
        await pilot.pause()
        assert ed.selected.kind == "free"                      # el hueco grande, elegido de serie
        ed.query_one(DataTable).focus()
        await pilot.press("enter")                             # Intro en un hueco: nueva partición
        await pilot.pause()
        assert isinstance(app.screen, PartitionDialog)
        await pilot.press("escape")
        await pilot.pause()
        ed.query_one("#pe-auto").press()
        await pilot.pause()
        uses = {a.mountpoint: a.path for a in ed.d.partitions}
        assert uses["/efi"] == "/dev/nvme0n1p1" and uses["/"] == ed.d.create[0].path
        assert app.panels[3].save(app.cfg) == []
        assert app.cfg.disk.create and app.cfg.disk.mode == "manual"


def test_hotkeys_are_initials_without_clashes():
    """Cada atajo es Alt + la inicial de su acción, y no hay dos iguales en la misma pantalla."""
    from isoinstall.keys import initial
    from isoinstall.screens.partedit import PartitionDialog
    app_keys = [b.key for b in IsoInstallApp.BINDINGS]
    assert app_keys == ["alt+c", "alt+a", "alt+s"]
    for b in IsoInstallApp.BINDINGS:
        assert b.key == f"alt+{initial(b.description)}"
    for screen in (InstallScreen, PartitionDialog):
        keys = [b.key for b in screen.BINDINGS] + app_keys
        own = [b.key for b in screen.BINDINGS]
        assert len(own) == len(set(own)), screen
        assert all(k.startswith("alt+") or k == "escape" for k in keys)


async def test_hotkey_works_while_typing(tmp_path, monkeypatch):
    """Alt+A vuelve al paso anterior."""
    monkeypatch.setattr("isoinstall.screens.network.sysdata.online", lambda *a, **k: True)
    app = make_app()
    async with app.run_test(size=SIZE) as pilot:
        await goto_next(pilot)
        assert app.index == 1
        await pilot.press("alt+a")
        await pilot.pause()
        assert app.index == 0


async def test_partition_editor_shrink_windows():
    """«Encoger…» sobre la partición de Windows: diálogo con la explicación, tamaño y hueco libre."""
    from textual.widgets import DataTable, Input, Select, Static
    from isoinstall.backend import resize
    from isoinstall.backend.hardware import GIB
    from isoinstall.screens.partedit import PartitionEditor, ShrinkDialog
    app = make_app()
    async with app.run_test(size=SIZE) as pilot:
        app._go(3)
        await pilot.pause()
        for b in app.query(RadioButton):
            if b.name == "manual":
                b.value = True
        await pilot.pause()
        ed = app.query_one(PartitionEditor)
        ed.query_one("#pe-disk", Select).value = "/dev/nvme0n1"
        await pilot.pause()
        win = next(i for i, r in enumerate(ed.rows) if r.kind == "part" and r.part.fstype == "ntfs")
        ed.query_one(DataTable).move_cursor(row=win)
        await pilot.pause()
        ed.query_one("#pe-shrink").press()
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert isinstance(app.screen, ShrinkDialog)
        assert any(resize.SAFE_CASE[:40] in str(s.content) for s in app.screen.query(Static))
        app.screen.query_one("#sd-size", Input).value = "250"
        app.screen.query_one("#sd-ok").press()
        await pilot.pause()
        assert not isinstance(app.screen, ShrinkDialog)
        (s,) = ed.d.shrink
        assert (s.end - s.start + 1) * 512 == 250 * GIB
        assert ed.selected.kind == "free"                    # se queda en el hueco liberado
        ed.query_one("#pe-auto").press()
        await pilot.pause()
        assert app.panels[3].save(app.cfg) == []
        assert app.cfg.disk.shrink == ed.d.shrink and app.cfg.disk.create[0].start > s.end


async def test_software_variants_are_exclusive():
    """Marcar «Brave (Flatpak)» desmarca «Brave» (y al revés): solo una variante por programa."""
    from textual.widgets import SelectionList
    app = make_app()
    async with app.run_test(size=SIZE) as pilot:
        app._go(6)
        await pilot.pause()
        browsers = app.query_one("#sel-browsers", SelectionList)
        assert "brave" in browsers.selected and "brave-flatpak" not in browsers.selected
        index = next(i for i in range(browsers.option_count)
                     if browsers.get_option_at_index(i).value == "brave-flatpak")
        browsers.highlighted = index
        browsers.focus()
        await pilot.press("space")                # como lo haría el usuario
        await pilot.pause()
        assert "brave-flatpak" in browsers.selected and "brave" not in browsers.selected
        assert "Flathub" in str(app.query_one("#sw-summary").render())


async def test_full_wizard_void(tmp_path, monkeypatch):
    """El mismo asistente con base Void: comandos de Void, sin systemd-boot ni snapshots."""
    monkeypatch.setattr("isoinstall.screens.network.sysdata.online", lambda *a, **k: True)
    monkeypatch.setattr("isoinstall.backend.runner.LOG_PATH", tmp_path / "log")
    cfg = initial_config({"base": "void", "distro_name": "Mi Void", "distro_id": "mivoid"})
    assert cfg.base == "void"
    app = IsoInstallApp(cfg, demo_hardware(), load_catalog(base="void"), dry_run=True, project={})
    async with app.run_test(size=SIZE) as pilot:
        for _ in range(3):
            await goto_next(pilot)
        assert app.index == 3
        snap = app.query("#snapshots")
        assert not snap or not snap.first().display
        app.query_one("#disk-device", Select).value = "/dev/sda"
        await pilot.pause()
        await goto_next(pilot)                   # → sistema
        assert app.index == 4, app.cfg.disk
        await goto_next(pilot)
        await goto_next(pilot)
        await goto_next(pilot)                   # → usuarios
        app.query_one("#username", Input).value = "ana"
        app.query_one("#pass1", Input).value = "x"
        app.query_one("#pass2", Input).value = "x"
        await goto_next(pilot)                   # → resumen
        assert app.index == 8, app.index
        app.query_one("#confirm", Checkbox).value = True
        await goto_next(pilot)
        assert isinstance(app.screen, InstallScreen)
        await app.workers.wait_for_complete()
        await pilot.pause()
        text = "\n".join(app.screen.log_lines)
        assert "xbps-install" in text and "xchroot /mnt" in text
        assert "/etc/runit/runsvdir/default" in text
        for arch_only in ("pacstrap", "arch-chroot", "systemctl", "mkinitcpio", "bootctl"):
            assert arch_only not in text, arch_only
        assert app.cfg.bootloader == "grub" and not app.cfg.disk.snapshots


async def test_partition_dialog_keeps_home_by_default():
    """Elegir /home sobre una partición con datos nunca activa «Formatear» por su cuenta."""
    from textual.widgets import Static, Switch
    from isoinstall.backend import partedit as pe
    from isoinstall.backend.config import DiskConfig
    from isoinstall.backend.hardware import GIB, Disk, Partition
    from isoinstall.screens.partedit import PartitionDialog
    part = Partition("/dev/sda3", 3, 2048, 100 * GIB // 512, "", "u3", "btrfs", "datos")
    disk = Disk("/dev/sda", 200 * GIB, table="gpt", partitions=[part])
    app = make_app()
    async with app.run_test(size=SIZE) as pilot:
        for fstype in ("ext4", "btrfs"):
            part.fstype = fstype
            got = []
            dlg = PartitionDialog(pe.regions(disk, DiskConfig())[0], disk, "btrfs", ["@", "@home"])
            app.push_screen(dlg, got.append)
            await pilot.pause()
            use, fs = dlg.query_one("#pd-use", Select), dlg.query_one("#pd-fs", Select)
            fmt = dlg.query_one("#pd-format", Switch)
            use.value = "/"
            await pilot.pause()
            assert fmt.value and "@home" in str(dlg.query_one("#pd-note", Static).content)
            use.value = "/home"
            await pilot.pause()
            assert (fs.value, fmt.value, fmt.disabled) == (fstype, False, False)
            fs.value = "xfs"                                  # otro sistema de ficheros: obligado
            await pilot.pause()
            assert fmt.value and fmt.disabled
            fs.value = fstype                                 # y al volver, se conserva otra vez
            await pilot.pause()
            assert not fmt.value and not fmt.disabled
            assert dlg.query_one("#pd-label", Input).value == "datos"
            assert dlg.query_one("#pd-subvol-box").display == (fstype == "btrfs")
            dlg.query_one("#pd-label", Input).value = "mis cosas"
            dlg.query_one("#pd-ok").press()
            await pilot.pause()
            assert got[0]["format"] is False and got[0]["label"] == "mis cosas"
            assert got[0]["subvol"] == "@home" and got[0]["use"] == "/home"
