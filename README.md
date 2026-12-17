# isobuilder

Constructor de ISOs de Arch Linux con **instalador propio en terminal** (Textual), al estilo del
desaparecido Anarchy Linux pero con aspecto moderno: color real, ratón y teclado, en kitty.

## Qué hace

- **Builder** (`isobuilder`, CLI y GUI PySide6): a partir de un proyecto TOML genera la ISO con
  `archiso` (perfil `releng`), compila lo que haga falta de AUR (Brave, drivers NVIDIA antiguos,
  yay solo si hace falta…) en un **repo local que viaja dentro de la ISO**, y empaqueta **tu configuración de Plasma**.
- **Instalador** (`isoinstall`): arranca solo en la ISO dentro de `cage` + `kitty` (respaldo:
  `foot` sin OpenGL y, por último, la consola). Asistente con:
  - disco entero, **junto a Windows/otro Linux** o **manual** (cfdisk + asignar puntos de montaje);
  - btrfs con subvolúmenes y **snapshots** (snapper + arrancar desde GRUB), ext4 o xfs;
  - GRUB (UEFI/BIOS, os-prober) o systemd-boot;
  - **los mejores drivers**: NVIDIA por generación (open / 580xx / 470xx / nouveau), híbridos,
    Broadcom `wl`, portátiles (touchpad, energía), firmware de audio;
  - escritorios: tu Plasma, Plasma, GNOME, XFCE, Hyprland, i3 o ninguno;
  - **catálogo de software** con casillas y lo recomendado marcado de serie;
  - resumen con confirmación escrita antes de borrar nada y log en vivo;
  - instalación desatendida con `isoinstall --config respuestas.json --yes`.

## Uso rápido

```bash
sudo pacman -S --needed archiso base-devel git qemu-desktop edk2-ovmf
pip install -e '.[gui,dev]'          # o en un venv

isobuilder new ~/midistro --name "Mi Distro"
isobuilder capture-plasma ~/midistro/distro.toml
isobuilder build ~/midistro/distro.toml          # --skip-aur para iterar rápido
isobuilder test-vm ~/midistro/out/midistro-*.iso  # --bios / --no-gl
isobuilder-gui                                    # lo mismo, con ventana
isoinstall --demo                                 # el instalador con hardware simulado
```

Fuera de la ISO live (o sin root) el instalador **siempre** funciona en modo prueba: muestra los
comandos sin ejecutarlos.

## Estructura

```
builder/isobuilder/core/   núcleo sin Qt: proyecto, repo local/AUR, Plasma, perfil, build
builder/isobuilder/gui/    GUI PySide6
builder/isobuilder/root_helper.py   lo único que corre como root (sudo/pkexec)
installer/isoinstall/backend/       plan de instalación declarativo (sin Textual), drivers, catálogo
installer/isoinstall/screens/       pasos del asistente en Textual
tests/                              pytest: plan en dry-run, piloto de Textual, GUI offscreen
```

Tests: `pytest`.
