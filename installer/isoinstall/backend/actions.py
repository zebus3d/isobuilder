"""Acciones atómicas de la instalación.

Cada paso del plan es una lista de acciones *declarativas*: se calculan de antemano a partir de
la configuración y el hardware detectado, sin ejecutar nada. Así se pueden mostrar en el resumen,
probar en dry-run y testear comparando listas.
"""

from __future__ import annotations

from dataclasses import dataclass, field

TARGET = "/mnt"


@dataclass(frozen=True)
class Cmd:
    """Un comando. Nunca pasa por la shell: argv es una lista."""

    argv: tuple[str, ...]
    stdin: str | None = None
    # Si es True, el stdin no se escribe en el log ni en pantalla (contraseñas).
    secret_stdin: bool = False
    # Si es False, un código de salida distinto de 0 no aborta la instalación.
    check: bool = True
    # Destructivo: borra datos (particionar, formatear). Se resalta en el resumen.
    destructive: bool = False
    # Si se indica, la salida estándar se AÑADE a este fichero del destino (p. ej. genfstab).
    stdout_to: str | None = None
    # Códigos de salida que cuentan como éxito (e2fsck -p devuelve 1 si corrigió algo).
    ok_codes: tuple[int, ...] = (0,)

    def __init__(self, *argv: str, stdin: str | None = None, secret_stdin: bool = False,
                 check: bool = True, destructive: bool = False, stdout_to: str | None = None,
                 ok_codes: tuple[int, ...] = (0,)) -> None:
        object.__setattr__(self, "argv", tuple(argv))
        object.__setattr__(self, "stdin", stdin)
        object.__setattr__(self, "secret_stdin", secret_stdin)
        object.__setattr__(self, "check", check)
        object.__setattr__(self, "destructive", destructive)
        object.__setattr__(self, "stdout_to", stdout_to)
        object.__setattr__(self, "ok_codes", tuple(ok_codes))

    def display(self) -> str:
        import shlex
        text = shlex.join(self.argv)
        if self.stdin is not None:
            text += " <<< " + ("********" if self.secret_stdin else repr(self.stdin))
        if self.stdout_to:
            text += f" >> {TARGET}{self.stdout_to}"
        return text


def chroot(*argv: str, **kw) -> Cmd:
    """Comando dentro del sistema instalado."""
    return Cmd("arch-chroot", TARGET, *argv, **kw)


@dataclass(frozen=True)
class WriteFile:
    """Escribe (o añade a) un fichero del sistema instalado. `path` es absoluto *dentro* del destino."""

    path: str
    content: str
    append: bool = False
    mode: int | None = None

    def display(self) -> str:
        verb = "añadir a" if self.append else "escribir"
        return f"{verb} {TARGET}{self.path} ({len(self.content.splitlines())} líneas)"


@dataclass(frozen=True)
class Guard:
    """Una comprobación de seguridad que hace el propio instalador (backend/guard.py): si algo no
    está como se esperaba, la instalación se para ahí. `payload` es JSON, para que el plan siga
    siendo solo datos."""

    kind: str
    payload: str
    what: str = ""

    def display(self) -> str:
        return f"comprobar: {self.what or self.kind}"


Action = Cmd | WriteFile | Guard


@dataclass
class Step:
    key: str
    title: str
    actions: list[Action] = field(default_factory=list)

    def add(self, *actions: Action) -> "Step":
        self.actions.extend(actions)
        return self

    @property
    def destructive(self) -> bool:
        return any(isinstance(a, Cmd) and a.destructive for a in self.actions)
