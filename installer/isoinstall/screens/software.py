from __future__ import annotations

import re
import subprocess

from textual.app import ComposeResult
from textual.containers import Horizontal
from textual.widgets import Button, Collapsible, Input, SelectionList, Static
from textual.widgets.selection_list import Selection

from .base import StepPanel, field_label

PKG_NAME = re.compile(r"^[a-z0-9@._+-]+$")


class SoftwareStep(StepPanel):
    TITLE = "Software"
    HELP = ("Lo marcado viene recomendado por la distro. Marca o desmarca lo que quieras "
            "(espacio o clic). Todo se puede cambiar después con el gestor de paquetes.")

    def compose(self) -> ComposeResult:
        yield from self.heading()
        with Horizontal(classes="row"):
            yield Button("Solo lo recomendado", id="sw-defaults")
            yield Button("Ninguno", id="sw-none")
        for cat in self.state.catalog.categories:
            with Collapsible(title=cat.name, collapsed=False, id=f"cat-{cat.id}"):
                if cat.id == "own":
                    yield Static("Hechos para esta distro. Ninguno es obligatorio: deja marcados "
                                 "solo los que quieras.", classes="step-help")
                yield SelectionList(*(Selection(f"[b]{i.name}[/b]  [dim]{i.description}[/dim]", i.id)
                                      for i in cat.items), id=f"sel-{cat.id}", classes="catalog")
        yield field_label("Otros paquetes (separados por espacios)",
                          "Nombres exactos de los repositorios oficiales, p. ej.: htop neovim")
        yield Input(id="extra", placeholder="htop neovim …")
        yield Static("", id="sw-summary", classes="step-help")

    def load(self, cfg) -> None:
        chosen = set(self.state.catalog.defaults() if cfg.software is None else cfg.software)
        self._apply(chosen)
        self.query_one("#extra", Input).value = " ".join(cfg.extra_packages)
        self._summary()

    def _apply(self, chosen: set[str]) -> None:
        for sl in self.query(SelectionList):
            sl.deselect_all()
            for item in self.state.catalog.items():
                if item.id in chosen:
                    try:
                        sl.select(item.id)
                    except Exception:  # noqa: BLE001 - no está en esta categoría
                        pass

    def _selected(self) -> list[str]:
        order = [i.id for i in self.state.catalog.items()]
        chosen = {v for sl in self.query(SelectionList) for v in sl.selected}
        return [i for i in order if i in chosen]

    def _summary(self) -> None:
        sel = self._selected()
        pkgs, _, repos = self.state.catalog.resolve(sel)
        chosen = set(sel)
        for cat in self.state.catalog.categories:
            n = sum(1 for i in cat.items if i.id in chosen)
            self.query_one(f"#cat-{cat.id}", Collapsible).title = \
                f"{cat.name}  ·  {n} de {len(cat.items)}"
        flatpaks = self.state.catalog.flatpaks(sel)
        text = f"{len(sel)} programas elegidos ({len(pkgs)} paquetes)."
        if flatpaks:
            text += f" {len(flatpaks)} de Flathub (se descargan al instalar)."
        if "multilib" in repos:
            text += " Se activará el repositorio multilib (32 bits)."
        self.query_one("#sw-summary", Static).update(text)

    def on_selection_list_selected_changed(self, _event) -> None:
        self._summary()

    def on_selection_list_selection_toggled(self, event: SelectionList.SelectionToggled) -> None:
        """Variantes del mismo programa («Brave» y «Brave (Flatpak)»): marcar una desmarca las
        demás, que pueden estar en otra lista."""
        item_id = event.selection.value
        if item_id not in event.selection_list.selected:
            return
        others = set(self.state.catalog.same_group(item_id))
        for sl in self.query(SelectionList):
            for other in others & set(sl.selected):
                sl.deselect(other)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "sw-defaults":
            self._apply(set(self.state.catalog.defaults()))
        elif event.button.id == "sw-none":
            self._apply(set())
        self._summary()

    def save(self, cfg) -> list[str]:
        cfg.software = self.state.catalog.exclusive(self._selected())
        extra = self.query_one("#extra", Input).value.split()
        bad = [p for p in extra if not PKG_NAME.match(p)]
        if bad:
            return [f"Nombre de paquete no válido: {', '.join(bad)}"]
        missing = [p for p in extra if not _package_exists(p)]
        if missing:
            return [f"No existen en los repositorios: {', '.join(missing)}"]
        cfg.extra_packages = extra
        return []


def _package_exists(name: str) -> bool:
    try:
        r = subprocess.run(["pacman", "-Si", name], capture_output=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return True  # sin pacman (p. ej. probando fuera de Arch): no bloquear
    return r.returncode == 0
