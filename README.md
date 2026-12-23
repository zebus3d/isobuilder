# isobuilder

Crea la **ISO de tu propia distribución**, basada en **Arch Linux** o en **Void Linux**: tus
programas, tu escritorio y tu configuración, ya puestos, con un **instalador propio en terminal**
(Textual) al estilo del desaparecido Anarchy Linux, pero con aspecto moderno: se maneja con ratón y
teclado, en kitty.

**Por qué existe.** Tengo varios equipos y en todos uso los mismos programas con la misma
configuración. Instalar cada uno a mano era repetir horas de trabajo: el sistema, los drivers, cada
programa, los ajustes de Plasma, los atajos… Con mi propia ISO ya preconfigurada, instalar un equipo
nuevo (o reinstalar uno) es arrancar del USB, contestar unas pocas preguntas y en unos minutos
tenerlo todo como en los demás.

## Capturas

Son dos programas distintos: el **builder**, que usas tú en tu equipo para crear la ISO, y el
**instalador**, que es lo que ve quien arranca esa ISO para instalar tu distro.

### El builder: crear la ISO de tu distro

Ventana de escritorio (PySide6) en tu equipo. Preparas la distro en cinco pasos y al final sale la
ISO, con lo que verá quien la instale.

| Inicio: ponerle nombre a la distro nueva | 1. Tu distro |
|---|---|
| ![Inicio](docs/capturas/builder-bienvenida.png) | ![Tu distro](docs/capturas/builder-tu-distro.png) |

| 2. Programas | 4. Crear la ISO |
|---|---|
| ![Programas](docs/capturas/builder-programas.png) | ![Crear la ISO](docs/capturas/builder-crear-iso.png) |

---

### El instalador: lo que ve quien arranca tu ISO

En terminal (kitty, a pantalla completa) y dentro de la ISO, con ratón y teclado. Lleva el nombre
de tu distro y los programas que elegiste en el builder. Capturas en modo prueba
(`isoinstall --demo`), que no toca ningún disco.

| 1. Bienvenida y tu equipo | 4. Dónde instalar (junto a Windows) |
|---|---|
| ![Bienvenida](docs/capturas/instalador-bienvenida.png?v=3) | ![Disco](docs/capturas/instalador-disco.png?v=3) |

| 6. Elegir el escritorio (Plasma, GNOME…) | 7. Elegir los programas |
|---|---|
| ![Escritorio](docs/capturas/instalador-escritorio.png?v=3) | ![Programas](docs/capturas/instalador-programas.png?v=3) |

| 9. Resumen antes de instalar | Instalación terminada |
|---|---|
| ![Resumen](docs/capturas/instalador-resumen.png?v=3) | ![Instalando](docs/capturas/instalador-instalando.png?v=3) |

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
  - disco entero, **junto a Windows/otro Linux** o **manual**, con un editor de particiones propio:
    crear, borrar, vaciar discos, asignar usos y **encoger** ntfs/ext4/btrfs moviendo solo su
    final (nunca su principio, que obliga a copiar todos los datos). Para sustituir otra distro:
    conserva tu `/home` sin formatear (también si es un subvolumen btrfs como `@home`) y le da a tu
    usuario el mismo UID que tenía, reutiliza la EFI y pone etiquetas. No se escribe nada hasta
    confirmar en el resumen, y antes de escribir se comprueba que los discos y sus particiones
    siguen como se leyeron (GParted, un USB enchufado…), que nada de lo que se borra o formatea
    sigue en uso (montado, swap, LVM o cifrado abierto) y, antes de formatear, que el kernel ve la
    tabla nueva. Si algo no cuadra, se para sin tocar nada más;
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

## ISOs de Void Linux

Con `[distro] base = "void"` (o `isobuilder new … --base void`, o «Basada en» en la GUI) sale una
ISO de Void Linux (glibc) con el mismo instalador. Si falta, la base es `arch`.

- **Nada que instalar en tu Arch**: al construir se descargan en `work/void-tools/`, a una versión
  fija y comprobada, `xbps-static` (sha256) y `void-mklive` (commit). Solo hacen falta `git`,
  `curl` y `tar`. `void-mklive` hace la ISO; el paso que necesita root es la orden `mklive` de
  `root_helper.py`, que vuelve a comprobar todos sus argumentos.
- El repo local (instalador, tu Plasma capturado y tus programas) se hace con `xbps-create` +
  `xbps-rindex`.
- El instalador usa `xbps-install`, `xchroot`, `xgenfstab`, `libc-locales`, dracut
  (`xbps-reconfigure -fa`) y servicios de **runit** (`/etc/runit/runsvdir/default`). Ofrece Plasma
  o ninguno, `linux` / `linux-lts` / `linux-mainline`, **solo GRUB** y **sin snapshots** (btrfs sí,
  con subvolúmenes). zram con `zramen`.
- **Descargas**: xbps baja de uno en uno y no tiene opción para hacerlo en paralelo. Al instalar se
  miden los mirrors del país y los tier 1 de Void (como en Arch: velocidad y rampa de conexiones;
  `repo-default` no, porque responde 429 a las descargas en paralelo), y `void_prefetch.py` baja
  los paquetes a la caché de xbps varios a la vez, repartidos entre los más rápidos. El sistema
  instalado se queda con el mirror más rápido en `/etc/xbps.d`. El builder hace lo mismo antes de
  void-mklive (y solo mide si hay bastante que bajar: los paquetes ya bajados se guardan en
  `work/void-tools/xbps-cache`).
- Forja, wpsradar (y la librería de Forja) solo aparecen si construye el usuario `zebus` o
  `zebus3d`: para cualquier otro, el builder no los muestra ni los mete en la ISO.
- NVIDIA: `nvidia` / `nvidia580` / `nvidia470` (del repo nonfree) o nouveau; Steam añade multilib.
- **Catálogo**: cada programa puede llevar `void_packages`, `void_services` y `void_flatpak`. Lo que no
  tiene nombre en Void se ofrece desde Flathub (Discord…) o no se ofrece (Brave va solo como
  Flatpak).
- **Tus programas**: se compilan con su PKGBUILD (makepkg, como en Arch) y se reempaquetan con
  `xbps-create`, con las dependencias de Void que dice `void/<receta>/void.toml` en la carpeta de
  recetas (las recetas de Arch, en `arch/`). Las librerías que no están en Void salen de su rueda
  de PyPI (`void.toml` con `pypi`, `version`, `wheel` y `sha256`) y entran solas si un programa
  las necesita. Lo que se compila contra librerías del sistema (Rust o C++ con Qt, como mmd-viewer)
  no se puede reempaquetar, porque el binario de Arch pide sus versiones (Qt 6.12; Void va por la
  6.11): con `container = true` y `makedepends` en su `void.toml`, las fuentes se bajan con el
  PKGBUILD y `prepare`/`build`/`package` se ejecutan dentro de un contenedor de Void (**podman**,
  sin root), contra las librerías de Void. La imagen con las herramientas se rehace cada semana.
  Una receta sin `void.toml` no va en la ISO (se avisa). Ejemplo:
  [zebus3d-packages](https://github.com/zebus3d/zebus3d-packages).
- **Todavía no**: AUR, repo propio para actualizar los equipos instalados y GNOME/XFCE/Hyprland/i3.
  Si el proyecto los tiene, se avisa al construir y se ignoran.
- En el live, el usuario `live` lo crea el initramfs de void-mklive al arrancar; el autologin de tty1 es
  `/etc/sv/agetty-tty1/conf` y Plasma arranca con `dbus-run-session`.

## El tema de la distro

Con `[theme]` en `distro.toml`, la distro lleva su propio tema global de Plasma, para todos los usuarios
y también en la sesión live. Lo que quede vacío es Brisa oscuro:

```toml
[theme]
colors = "theme/Mio.colors"                 # esquema de colores
icons = "~/.local/share/icons/haptic-dark"   # carpeta de un tema de iconos
cursors = "~/.icons/Bibata-Modern-Ice"      # carpeta de un tema de punteros
decoration = "~/github/kde-themes/aurorae/DarkOne"   # carpeta de una decoración Aurorae
borders = "None"                            # bordes de ventana: None, Tiny, Normal, Large…
```

Las rutas son relativas al proyecto, absolutas o con `~`. El color de acento de Plasma no va dentro
del `.colors`: si usas uno, hay que darle el esquema ya teñido.

## Uso rápido

```bash
sudo pacman -S --needed archiso base-devel git qemu-desktop edk2-ovmf
pip install -e '.[gui,dev]'          # o en un venv

isobuilder new ~/midistro --name "Mi Distro"     # --base void para una de Void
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
builder/isobuilder/core/void/       ISOs de Void: herramientas, repo xbps, void-mklive
builder/isobuilder/gui/    GUI PySide6
builder/isobuilder/root_helper.py   lo único que corre como root (sudo/pkexec)
installer/isoinstall/backend/       plan de instalación declarativo (sin Textual), drivers, catálogo
                                    (plan.py: Arch; plan_void.py: Void; distro.py: lo que cambia)
installer/isoinstall/screens/       pasos del asistente en Textual
tests/                              pytest: plan en dry-run, piloto de Textual, GUI offscreen
```

Tests: `pytest`.
