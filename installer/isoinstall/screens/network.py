from __future__ import annotations

import subprocess

from textual import work
from textual.app import ComposeResult
from textual.containers import Horizontal
from textual.widgets import Button, DataTable, Input, Static

from ..backend import sysdata
from .base import StepPanel, field_label


class NetworkStep(StepPanel):
    TITLE = "Red"
    HELP = "Hace falta Internet para descargar los paquetes. Con cable suele funcionar solo."

    def compose(self) -> ComposeResult:
        yield from self.heading()
        yield Static("Comprobando…", id="net-status", classes="card")
        with Horizontal(classes="row"):
            yield Button("Comprobar de nuevo", id="net-check")
            yield Button("Buscar redes Wi-Fi", id="wifi-scan")
            yield Button("Terminal (iwctl)", id="wifi-shell",
                         tooltip="Abre iwctl para casos raros (redes ocultas, WPA Enterprise…)")
        yield DataTable(id="wifi-list", cursor_type="row", zebra_stripes=True)
        yield field_label("Contraseña de la red elegida")
        yield Input(password=True, id="wifi-pass", placeholder="Vacío si la red es abierta")
        yield Button("Conectar", id="wifi-connect", variant="primary")

    def on_mount(self) -> None:
        table = self.query_one("#wifi-list", DataTable)
        table.add_columns("Red", "Seguridad", "Señal")
        table.display = False

    def load(self, cfg) -> None:
        self.check()

    @work(thread=True, exclusive=True, group="net")
    def check(self) -> None:
        ok = sysdata.online()
        self.state.online = ok
        if ok:
            self.app.call_from_thread(self.app.locate)   # con red nueva, ya se puede ubicar
            self.app.call_from_thread(self.app.prefetch_mirrors)
        devs = sysdata.wifi_devices()
        text = ("[green]● Conectado a Internet[/green]" if ok else
                "[red]● Sin conexión[/red]" + (" — elige una red Wi-Fi" if devs else
                                                " — conecta un cable de red"))
        if devs:
            text += f"\nTarjeta Wi-Fi: {', '.join(devs)}"
        self.app.call_from_thread(self.query_one("#net-status", Static).update, text)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        match event.button.id:
            case "net-check":
                self.check()
            case "wifi-scan":
                self.scan()
            case "wifi-connect":
                self.connect()
            case "wifi-shell":
                devs = sysdata.wifi_devices()
                with self.app.suspend():
                    print("iwctl: 'station <tarjeta> get-networks', 'station <tarjeta> connect <red>', "
                          "'exit' para volver al instalador.")
                    if devs:
                        print(f"Tu tarjeta: {devs[0]}")
                    subprocess.run(["iwctl"])
                self.check()

    @work(thread=True, exclusive=True, group="net")
    def scan(self) -> None:
        devs = sysdata.wifi_devices()
        if not devs:
            self.app.call_from_thread(self.app.notify, "No hay tarjeta Wi-Fi.", severity="warning")
            return
        self.app.call_from_thread(self.app.notify, "Buscando redes…")
        nets = sysdata.scan_wifi(devs[0])

        def fill() -> None:
            table = self.query_one("#wifi-list", DataTable)
            table.clear()
            for ssid, sec, signal in nets:
                table.add_row(ssid, sec, signal, key=ssid)
            table.display = True
        self.app.call_from_thread(fill)

    @work(thread=True, exclusive=True, group="net")
    def connect(self) -> None:
        table = self.query_one("#wifi-list", DataTable)
        devs = sysdata.wifi_devices()
        if not devs or table.row_count == 0:
            self.app.call_from_thread(self.app.notify, "Busca y elige una red primero.", severity="warning")
            return
        ssid = table.get_row_at(table.cursor_row)[0]
        password = self.query_one("#wifi-pass", Input).value
        ok, msg = sysdata.connect_wifi(devs[0], ssid, password)
        self.app.call_from_thread(self.app.notify, msg, severity="information" if ok else "error")
        self.check()

    def save(self, cfg) -> list[str]:
        if not self.state.online and not self.state.dry_run:
            return ["Sin conexión a Internet: conéctate antes de seguir."]
        return []
