# isobuilder

Constructor de ISOs de Arch Linux con **instalador propio en terminal** (Textual), al estilo del
desaparecido Anarchy Linux pero con aspecto moderno: se maneja con ratón y teclado, en kitty.

## Capturas

**Builder**: preparar la distro en cinco pasos, con lo que verá quien la instale.

| Inicio: ponerle nombre a la distro nueva | 1. Tu distro |
|---|---|
| ![Inicio](docs/capturas/builder-bienvenida.png) | ![Tu distro](docs/capturas/builder-tu-distro.png) |

| 2. Programas | 4. Crear la ISO |
|---|---|
| ![Programas](docs/capturas/builder-programas.png) | ![Crear la ISO](docs/capturas/builder-crear-iso.png) |

**Instalador**: en terminal (kitty), con ratón y teclado. Capturas en modo prueba (`isoinstall --demo`).

| 1. Bienvenida y tu equipo | 4. Dónde instalar (junto a Windows) |
|---|---|
| ![Bienvenida](docs/capturas/instalador-bienvenida.png) | ![Disco](docs/capturas/instalador-disco.png) |

| 6. Elegir el escritorio (Plasma, GNOME…) | 7. Elegir los programas |
|---|---|
| ![Escritorio](docs/capturas/instalador-escritorio.png) | ![Programas](docs/capturas/instalador-programas.png) |

| 9. Resumen antes de instalar | Instalación terminada |
|---|---|
| ![Resumen](docs/capturas/instalador-resumen.png) | ![Instalando](docs/capturas/instalador-instalando.png) |

## Qué hace

- **Builder** (`isobuilder`, CLI y GUI PySide6): a partir de un proyecto TOML genera la ISO con
  `archiso` (perfil `releng`) y empaqueta **tu configuración de Plasma**. Lo que no está en los
  repos oficiales (de AUR: Brave, drivers NVIDIA antiguos, yay si hace falta; y tus programas
  propios) se compila al construir y va precompilado dentro de la ISO, para instalarlo sin
  compilar nada. Ese repo solo se usa durante la instalación: después, el sistema se actualiza
  por internet como cualquier Arch (`pacman` los oficiales, `yay` los de AUR). Tus programas
  se actualizan si los publicas en un repo de pacman firmado (`[own] remote_name`, `remote_url`
  y `remote_key`): el instalador mete su clave y su sección en el `pacman.conf` instalado. Lo
  que no publiques ahí se queda en la versión de la ISO.
- **ISO con dos entradas de arranque**:
  - **Instalar** (la primera): el instalador a pantalla completa del tirón, dentro de `cage` +
    `kitty` (respaldo: `foot` sin OpenGL y, por último, la consola).
  - **Live con escritorio** (`[live] desktop = true`, de serie): Plasma con el instalador en una
    ventana de kitty, y Dolphin («Abrir como administrador»), GParted, Kate y Konsole a mano. Sirve
    para, antes de instalar, montar tu disco y renombrar tu `/home/<usuario>` para reinstalar con
    el mismo nombre sin heredar su configuración. Usuario `live` sin contraseña y con sudo.
- **Instalador** (`isoinstall`). Atajos: Alt + la inicial de la acción (Alt+C continuar, Alt+A
  atrás, Alt+S salir). Asistente con:
  - disco entero, **junto a Windows/otro Linux** o **manual** (cfdisk + asignar puntos de montaje);
  - btrfs con subvolúmenes y **snapshots** (snapper + arrancar desde GRUB), ext4 o xfs;
  - GRUB (UEFI/BIOS, os-prober) o systemd-boot;
  - **los mejores drivers**: NVIDIA por generación (open / 580xx / 470xx / nouveau), híbridos,
    Broadcom `wl`, portátiles (touchpad, energía), firmware de audio;
  - escritorios: tu Plasma, Plasma, GNOME, XFCE, Hyprland, i3 o ninguno;
  - **catálogo de software** con casillas y lo recomendado marcado de serie; cada programa
    viene de los repos, de AUR o de **Flathub** (Flatpak y Flathub se añaden solos), y un
    mismo programa puede ofrecerse en variantes a elegir una («Firefox» o «Firefox (Flatpak)»);
  - **tus propios programas** (carpeta de PKGBUILD): eliges en el builder cuáles van en la ISO
    y cuáles salen marcados; las librerías que necesiten entran solas;
  - mirrors: al instalar mide los más rápidos en ese momento (del país, o de todo el mundo);
  - resumen con confirmación escrita antes de borrar nada y log en vivo;
  - instalación desatendida con `isoinstall --config respuestas.json --yes`.

## Uso rápido

```bash
sudo pacman -S --needed archiso base-devel git qemu-desktop edk2-ovmf
pip install -e '.[gui,dev]'          # o en un venv

isobuilder new ~/midistro --name "Mi Distro"
isobuilder capture-plasma ~/midistro/distro.toml
isobuilder build ~/midistro/distro.toml          # --skip-aur --fast para iterar rápido
isobuilder test-vm ~/midistro/out/midistro-*.iso  # --bios / --no-gl / --qemu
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
