from __future__ import annotations

from rich.table import Table
from rich.text import Text
from textual.app import ComposeResult
from textual.widgets import Static

from ..keys import key_name
from ..backend.hardware import human_size
from ..backend.sysdata import memory_bytes
from .base import StepPanel

# Qué viene después, en lenguaje llano: así se sabe cuánto queda y qué se va a preguntar.
ROADMAP = [
    ("Idioma y región", "idioma, teclado y hora"),
    ("Red", "conexión a Internet (Wi-Fi o cable)"),
    ("Disco", "dónde se instala: el disco entero o junto a otro sistema"),
    ("Sistema, escritorio y programas", "ya viene todo elegido; cambia lo que quieras"),
    ("Tu usuario", "tu nombre y tu contraseña"),
]

KEYS = [("Tab", "pasar al siguiente control"), ("Intro", "aceptar / elegir"),
        (key_name("Continuar"), "continuar al siguiente paso"), (key_name("Atrás"), "paso anterior"),
        (key_name("Salir"), "salir sin instalar")]


def grid(title: str = "") -> Table:
    """Tabla sin bordes de dos columnas: alinea bien aunque el texto ocupe varias líneas."""
    t = Table.grid(padding=(0, 3))
    t.add_column(style="bold", no_wrap=True)
    t.add_column()
    if title:
        t.title, t.title_justify, t.title_style = title, "left", "bold"
    return t


class WelcomeStep(StepPanel):
    TITLE = "Bienvenida"

    def compose(self) -> ComposeResult:
        yield Static("", id="welcome-banner", classes="banner")
        yield Static("", id="welcome-roadmap", classes="card")
        yield Static("", id="welcome-hw", classes="card")
        yield Static("", id="welcome-keys", classes="step-help")

    def load(self, cfg) -> None:
        hw = self.state.hw
        self.query_one("#welcome-banner", Static).update(Text.assemble(
            ("Bienvenido a " + cfg.distro_name, "bold"), "\n",
            "Instalarlo lleva unos minutos. No se borra nada hasta que lo confirmes al final."))

        road = grid("Lo que vamos a hacer")
        for i, (title, what) in enumerate(ROADMAP, 1):
            road.add_row(f"{i}. {title}", Text(what, style="dim"))
        self.query_one("#welcome-roadmap", Static).update(road)

        table = grid("Tu equipo")
        notes = self.state.driver_preview().notes or ["los drivers libres de siempre"]
        kind = "Portátil" if hw.laptop else "Sobremesa"
        if hw.virtual_machine:
            kind += f" · máquina virtual ({hw.virtual_machine})"
        disks = "\n".join(f"{d.model or d.path} ({human_size(d.size)})" for d in hw.disks) or "ninguno"
        for key, value in [("Arranque", "UEFI" if hw.uefi else "BIOS (legacy)"),
                           ("Procesador", hw.cpu_vendor.upper() or "desconocido"),
                           ("Memoria", human_size(memory_bytes())),
                           ("Tipo", kind),
                           ("Discos", disks),
                           ("Drivers", "\n".join(notes))]:
            table.add_row(key, value)
        self.query_one("#welcome-hw", Static).update(table)

        keys = Table.grid(padding=(0, 2))
        keys.add_column(no_wrap=True, justify="right")
        keys.add_column()
        for key, what in KEYS:
            # Como en el pie: la tecla en el color de acento, sin cajas.
            keys.add_row(Text(key, style=f"bold {self.app.current_theme.primary}"), what)
        keys.add_row("", Text("El ratón también funciona.", style="italic"))
        self.query_one("#welcome-keys", Static).update(keys)
