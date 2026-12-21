"""Ejecuta un plan paso a paso, o lo simula (dry-run).

Emite eventos por un callback para que la interfaz pinte el progreso y el log. Todo lo que se
ejecuta queda en el log (`/tmp/isoinstall.log`), salvo el stdin secreto (contraseñas).
"""

from __future__ import annotations

import os
import re
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .actions import TARGET, Cmd, Guard, Step, WriteFile

LOG_PATH = Path("/tmp/isoinstall.log")
# Carpeta que contiene el paquete isoinstall (/usr/lib/isoinstall en la ISO). Solo el lanzador
# la pone en sys.path: sin esto, los `python3 -m isoinstall.…` del plan no encuentran el módulo.
PACKAGE_ROOT = str(Path(__file__).resolve().parents[2])


def child_env(**extra: str) -> dict[str, str]:
    """Entorno para los subprocesos: el de ahora con PACKAGE_ROOT delante en PYTHONPATH."""
    path = os.pathsep.join(p for p in (PACKAGE_ROOT, os.environ.get("PYTHONPATH", "")) if p)
    return dict(os.environ, PYTHONPATH=path, **extra)


@dataclass
class Event:
    kind: str           # step-start, step-done, line, command, failed, finished
    step: str = ""
    text: str = ""
    index: int = 0
    total: int = 0


class StepFailed(Exception):
    def __init__(self, step: Step, action, returncode: int, tail: list[str]) -> None:
        super().__init__(f"Falló «{step.title}»: {action.display()} (código {returncode})")
        self.step, self.action, self.returncode, self.tail = step, action, returncode, tail


class Executor:
    def __init__(self, on_event: Callable[[Event], None] | None = None, dry_run: bool = False,
                 log_path: Path = LOG_PATH, target: str = TARGET) -> None:
        self.on_event = on_event or (lambda e: None)
        self.dry_run = dry_run
        self.log_path = log_path
        self.target = target
        self.cancelled = False
        self._proc: subprocess.Popen | None = None

    # --- API ---------------------------------------------------------------------------------

    def run(self, steps: list[Step]) -> None:
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        with self.log_path.open("a", encoding="utf-8") as log:
            self._log = log
            self._write_log(f"=== isoinstall {'(dry-run) ' if self.dry_run else ''}"
                            f"{time.strftime('%Y-%m-%d %H:%M:%S')} ===")
            total = len(steps)
            for i, step in enumerate(steps):
                if self.cancelled:
                    raise InterruptedError("Instalación cancelada")
                self._emit(Event("step-start", step.key, step.title, i, total))
                for action in step.actions:
                    self._do(step, action)
                self._emit(Event("step-done", step.key, step.title, i + 1, total))
            self._emit(Event("finished", total=total, index=total))

    def cancel(self) -> None:
        self.cancelled = True
        if self._proc and self._proc.poll() is None:
            self._proc.terminate()

    # --- interno -----------------------------------------------------------------------------

    def _emit(self, event: Event) -> None:
        if event.kind == "step-start":       # con la hora: así se ve cuánto tarda cada paso
            self._write_log(f"[{event.kind} {time.strftime('%H:%M:%S')}] {event.text}")
        elif event.kind in ("command", "failed"):
            self._write_log(f"[{event.kind}] {event.text}")
        self.on_event(event)

    def _write_log(self, text: str) -> None:
        self._log.write(text + "\n")
        self._log.flush()

    def _line(self, step: Step, text: str) -> None:
        self._write_log(text)
        self.on_event(Event("line", step.key, text))

    def _do(self, step: Step, action) -> None:
        self._emit(Event("command", step.key, action.display()))
        if self.dry_run:
            return
        if isinstance(action, WriteFile):
            self._write_file(action)
        elif isinstance(action, Guard):
            self._guard(step, action)
        elif isinstance(action, Cmd):
            self._run_cmd(step, action)

    def _guard(self, step: Step, g: Guard) -> None:
        from . import guard
        try:
            guard.run(g.kind, g.payload)
        except guard.GuardFailed as exc:
            lines = str(exc).splitlines()
            for line in lines:
                self._line(step, line)
            raise StepFailed(step, g, 1, lines) from exc
        self._line(step, "  bien")

    def _write_file(self, wf: WriteFile) -> None:
        path = Path(self.target + wf.path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a" if wf.append else "w", encoding="utf-8") as fh:
            fh.write(wf.content)
        if wf.mode is not None:
            os.chmod(path, wf.mode)

    def _run_cmd(self, step: Step, cmd: Cmd) -> None:
        out_file = None
        if cmd.stdout_to:
            out_path = Path(self.target + cmd.stdout_to)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_file = out_path.open("a", encoding="utf-8")
        tail: list[str] = []
        env = child_env(LC_ALL="C.UTF-8", TERM="dumb")
        try:
            self._proc = subprocess.Popen(
                cmd.argv, stdin=subprocess.PIPE if cmd.stdin is not None else subprocess.DEVNULL,
                stdout=out_file or subprocess.PIPE,
                stderr=subprocess.PIPE if out_file else subprocess.STDOUT,
                text=True, bufsize=1, env=env)
        except OSError as exc:
            if out_file:
                out_file.close()
            raise StepFailed(step, cmd, 127, [str(exc)]) from exc
        proc = self._proc
        if cmd.stdin is not None:
            proc.stdin.write(cmd.stdin)
            proc.stdin.close()
        stream = proc.stderr if out_file else proc.stdout
        for raw in stream:
            line = raw.rstrip("\n")
            if PROGRESS_RE.search(line):
                continue        # sin terminal, xbps-install escribe una línea por cada % de descarga
            tail = (tail + [line])[-40:]
            self._line(step, line)
        rc = proc.wait()
        if out_file:
            out_file.close()
        self._proc = None
        if rc not in cmd.ok_codes:
            if cmd.check:
                self._emit(Event("failed", step.key, f"{cmd.display()} → código {rc}"))
                raise StepFailed(step, cmd, rc, tail)
            self._line(step, f"(aviso: {cmd.argv[0]} terminó con código {rc}; se continúa)")


# «linux-firmware-…xbps: [437MB 9%] 9475KB/s ETA: 00m49s»: el progreso de descarga de xbps.
PROGRESS_RE = re.compile(r"\[\S+ \d+%\] .* ETA: ")


def copy_log_to_target(target: str = TARGET, log_path: Path = LOG_PATH) -> None:
    dest = Path(target) / "var/log/isoinstall.log"
    if dest.parent.is_dir() and log_path.is_file():
        dest.write_text(log_path.read_text(encoding="utf-8"), encoding="utf-8")
