from __future__ import annotations

from textual.app import ComposeResult
from textual.widgets import OptionList, Static
from textual.widgets.option_list import Option

from .base import StepPanel


class DesktopStep(StepPanel):
    TITLE = "Escritorio"
    HELP = "Elige el entorno gráfico. Podrás instalar otros más tarde."

    def compose(self) -> ComposeResult:
        yield from self.heading()
        yield OptionList(id="desktops")
        yield Static("", id="desktop-detail", classes="card")

    def load(self, cfg) -> None:
        ol = self.query_one("#desktops", OptionList)
        ol.clear_options()
        ids = list(self.state.profiles)
        for pid, prof in self.state.profiles.items():
            ol.add_option(Option(f"[b]{prof.name}[/b]\n[dim]{prof.description}[/dim]\n", id=pid))
        if cfg.desktop in ids:
            ol.highlighted = ids.index(cfg.desktop)
        self._detail(cfg.desktop)

    def on_option_list_option_highlighted(self, event: OptionList.OptionHighlighted) -> None:
        self._detail(event.option.id)

    def _detail(self, pid: str | None) -> None:
        prof = self.state.profiles.get(pid or "")
        if prof is None:
            return
        dm = prof.display_manager or "ninguno (inicio en consola)"
        pkgs = ", ".join(prof.packages) or "—"
        self.query_one("#desktop-detail", Static).update(
            f"[b]{prof.name}[/b]\nInicio de sesión: {dm}\n[dim]Paquetes: {pkgs}[/dim]")

    def save(self, cfg) -> list[str]:
        ol = self.query_one("#desktops", OptionList)
        if ol.highlighted is None:
            return ["Elige un escritorio."]
        cfg.desktop = ol.get_option_at_index(ol.highlighted).id
        return []
