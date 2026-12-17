from __future__ import annotations

import re

from textual.app import ComposeResult
from textual.containers import Horizontal
from textual.widgets import Input, Static, Switch

from .base import StepPanel, field_label


class UsersStep(StepPanel):
    TITLE = "Tu usuario"

    def compose(self) -> ComposeResult:
        yield from self.heading()
        yield field_label("Nombre completo (opcional)")
        yield Input(id="fullname", placeholder="Ana Pérez")
        yield field_label("Nombre de usuario", "Minúsculas, números, - y _. Empieza por letra.")
        yield Input(id="username", restrict=r"[a-z0-9_-]*", max_length=32, placeholder="ana")
        yield field_label("Contraseña")
        yield Input(id="pass1", password=True)
        yield field_label("Repite la contraseña")
        yield Input(id="pass2", password=True)
        with Horizontal(classes="row"):
            yield Switch(id="sudo")
            yield Static("Puede administrar el equipo (sudo)", classes="switch-label")
        yield Static("Root", classes="section")
        with Horizontal(classes="row"):
            yield Switch(id="lock-root")
            yield Static("Bloquear la cuenta root (recomendado: se administra con sudo)",
                         classes="switch-label")
        yield field_label("Contraseña de root")
        yield Input(id="rootpass1", password=True)
        yield Input(id="rootpass2", password=True, placeholder="Repite la contraseña de root")

    def load(self, cfg) -> None:
        u = cfg.user
        self.query_one("#fullname", Input).value = u.full_name
        self.query_one("#username", Input).value = u.username
        self.query_one("#pass1", Input).value = u.password
        self.query_one("#pass2", Input).value = u.password
        self.query_one("#sudo", Switch).value = u.sudo
        self.query_one("#lock-root", Switch).value = cfg.lock_root
        self._root_visibility()

    def on_switch_changed(self, event: Switch.Changed) -> None:
        if event.switch.id == "lock-root":
            self._root_visibility()

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "fullname" and not self.query_one("#username", Input).value:
            first = (event.value.split() or [""])[0].lower()
            self.query_one("#username", Input).placeholder = re.sub(r"[^a-z0-9_-]", "", first) or "ana"

    def _root_visibility(self) -> None:
        locked = self.query_one("#lock-root", Switch).value
        for wid in ("#rootpass1", "#rootpass2"):
            self.query_one(wid, Input).display = not locked

    def save(self, cfg) -> list[str]:
        u = cfg.user
        u.full_name = self.query_one("#fullname", Input).value.strip().replace(":", "")
        u.username = self.query_one("#username", Input).value.strip()
        p1, p2 = self.query_one("#pass1", Input).value, self.query_one("#pass2", Input).value
        u.sudo = self.query_one("#sudo", Switch).value
        cfg.lock_root = self.query_one("#lock-root", Switch).value
        errors = []
        if not re.match(r"^[a-z_][a-z0-9_-]{0,31}$", u.username):
            errors.append("Nombre de usuario no válido.")
        elif u.username in {"root", "bin", "daemon", "nobody", "http", "mail", "ftp"}:
            errors.append("Ese nombre de usuario está reservado por el sistema.")
        if not p1:
            errors.append("Pon una contraseña.")
        elif p1 != p2:
            errors.append("Las contraseñas no coinciden.")
        else:
            u.password = p1
        if not u.sudo and cfg.lock_root:
            errors.append("Sin sudo y con root bloqueado nadie podría administrar el equipo.")
        if not cfg.lock_root:
            r1, r2 = self.query_one("#rootpass1", Input).value, self.query_one("#rootpass2", Input).value
            if not r1:
                errors.append("Pon contraseña de root o bloquea la cuenta.")
            elif r1 != r2:
                errors.append("Las contraseñas de root no coinciden.")
            else:
                cfg.root_password = r1
        return errors
