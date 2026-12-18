"""Ejecutar comandos del builder con salida en vivo, log y dry-run. Sin Qt: lo usan CLI y GUI."""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable


class BuildError(RuntimeError):
    pass


@dataclass
class Event:
    kind: str           # step, line, command, auth (se va a pedir la contraseña), done, error
    text: str = ""
    index: int = 0
    total: int = 0


Listener = Callable[[Event], None]


class Runner:
    def __init__(self, on_event: Listener | None = None, dry_run: bool = False,
                 log_path: Path | None = None, interactive: bool | None = None) -> None:
        self.on_event = on_event or (lambda e: None)
        self.dry_run = dry_run
        self.log_path = log_path
        # Con terminal: sudo puede pedir la contraseña. Sin ella (GUI): pkexec.
        self.interactive = sys.stdin.isatty() if interactive is None else interactive
        self._proc: subprocess.Popen | None = None
        self.cancelled = False

    def emit(self, kind: str, text: str = "", index: int = 0, total: int = 0) -> None:
        if self.log_path:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with self.log_path.open("a", encoding="utf-8") as fh:
                fh.write(("$ " if kind == "command" else "== " if kind == "step" else "") + text + "\n")
        self.on_event(Event(kind, text, index, total))

    def run(self, argv: list[str], cwd: Path | None = None, env: dict | None = None,
            check: bool = True, capture: bool = False) -> str:
        """Ejecuta y transmite la salida línea a línea. Devuelve la salida si capture=True."""
        if self.cancelled:
            raise BuildError("Cancelado")
        self.emit("command", shlex.join(argv) + (f"   (en {cwd})" if cwd else ""))
        if self.dry_run:
            return ""
        out: list[str] = []
        try:
            self._proc = subprocess.Popen(argv, cwd=cwd, env={**os.environ, **(env or {})},
                                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                          stdin=None if self.interactive else subprocess.DEVNULL,
                                          text=True, bufsize=1)
        except OSError as exc:
            raise BuildError(f"No se puede ejecutar {argv[0]}: {exc}") from exc
        for line in self._proc.stdout:
            line = line.rstrip("\n")
            if capture:
                out.append(line)
            self.emit("line", line)
        rc = self._proc.wait()
        self._proc = None
        if rc != 0 and check:
            raise BuildError(f"{argv[0]} terminó con código {rc}")
        return "\n".join(out)

    def run_root(self, argv: list[str], reason: str = "", **kw) -> str:
        """Como run, pero con privilegios: directo si ya somos root, sudo con terminal, pkexec sin ella.
        reason se avisa antes (evento «auth»): ni sudo ni pkexec dicen para qué es la contraseña."""
        if os.geteuid() == 0:
            return self.run(argv, **kw)
        if reason:
            self.emit("auth", reason)
        if self.interactive and shutil.which("sudo"):
            return self.run(["sudo", *argv], **kw)
        if shutil.which("pkexec"):
            return self.run(["pkexec", *argv], **kw)
        raise BuildError("Hace falta root y no hay sudo ni pkexec.")

    def cancel(self) -> None:
        self.cancelled = True
        if self._proc and self._proc.poll() is None:
            self._proc.terminate()
