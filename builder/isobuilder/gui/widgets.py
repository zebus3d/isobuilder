"""Widgets pequeños reutilizables de la GUI."""

from __future__ import annotations

from PySide6.QtCore import QPointF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QHBoxLayout, QLabel,
                               QLineEdit, QListWidget, QPushButton, QVBoxLayout, QWidget)

from . import qss


class ChevronCombo(QComboBox):
    """QComboBox con flecha visible: con el drop-down estilado por QSS, Qt deja de pintarla."""

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        p = QPainter(self)
        try:
            p.setRenderHint(QPainter.Antialiasing)
            p.setPen(QPen(QColor(qss.MUTED), 1.6))
            cx, cy = self.width() - 14, self.height() / 2
            path = QPainterPath(QPointF(cx - 4, cy - 2))
            path.lineTo(cx, cy + 2)
            path.lineTo(cx + 4, cy - 2)
            p.drawPath(path)
        finally:
            p.end()


def label(text: str, name: str = "", wrap: bool = True) -> QLabel:
    lab = QLabel(text)
    if name:
        lab.setObjectName(name)
    lab.setWordWrap(wrap)
    return lab


def button(text: str, tooltip: str, name: str = "", slot=None) -> QPushButton:
    b = QPushButton(text)
    b.setToolTip(tooltip)
    if name:
        b.setObjectName(name)
    if slot:
        b.clicked.connect(slot)
    return b


def combo(options: list[tuple[str, str]], tooltip: str, editable: bool = False) -> ChevronCombo:
    c = ChevronCombo()
    c.setEditable(editable)
    for text, data in options:
        c.addItem(text, data)
    c.setToolTip(tooltip)
    return c


def set_combo(c: QComboBox, value: str) -> None:
    i = c.findData(value)
    if i >= 0:
        c.setCurrentIndex(i)
    elif c.isEditable():
        c.setEditText(value)


def combo_value(c: QComboBox) -> str:
    if c.isEditable():
        text = c.currentText().strip()
        i = c.findText(text)
        return c.itemData(i) if i >= 0 else text
    return c.currentData()


class ListEditor(QWidget):
    """Lista de cadenas con campo para añadir y botón para quitar."""

    changed = Signal()

    def __init__(self, placeholder: str, tooltip: str, validator=None) -> None:
        super().__init__()
        self.setObjectName("Transparent")
        self.validator = validator
        self.list = QListWidget()
        self.list.setToolTip(tooltip)
        self.list.setSelectionMode(QListWidget.ExtendedSelection)
        self.input = QLineEdit()
        self.input.setPlaceholderText(placeholder)
        self.input.setToolTip("Escribe uno o varios nombres separados por espacios y pulsa Intro.")
        self.input.returnPressed.connect(self._add)
        add = button("Añadir", "Añade lo escrito a la lista.", slot=self._add)
        rm = button("Quitar", "Quita los elementos seleccionados.", slot=self._remove)
        self.error = label("", "Error")
        self.error.hide()
        row = QHBoxLayout()
        row.addWidget(self.input, 1)
        row.addWidget(add)
        row.addWidget(rm)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.list, 1)
        lay.addLayout(row)
        lay.addWidget(self.error)

    def values(self) -> list[str]:
        return [self.list.item(i).text() for i in range(self.list.count())]

    def set_values(self, values: list[str]) -> None:
        self.list.clear()
        self.list.addItems(values)

    def _add(self) -> None:
        new = [v for v in self.input.text().split() if v not in self.values()]
        if self.validator:
            bad = [v for v in new if not self.validator(v)]
            if bad:
                self.error.setText("No válido: " + ", ".join(bad))
                self.error.show()
                return
        self.error.hide()
        self.list.addItems(new)
        self.input.clear()
        if new:
            self.changed.emit()

    def _remove(self) -> None:
        for item in self.list.selectedItems():
            self.list.takeItem(self.list.row(item))
        self.changed.emit()


class FormDialog(QDialog):
    """Diálogo con campos de texto; `values()` devuelve {clave: texto}."""

    def __init__(self, parent, title: str, fields: list[tuple[str, str, str, str]]) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(480)
        lay = QVBoxLayout(self)
        self.inputs: dict[str, QLineEdit] = {}
        for key, text, value, tip in fields:
            lay.addWidget(label(text, "Section"))
            edit = QLineEdit(value)
            edit.setToolTip(tip)
            lay.addWidget(edit)
            self.inputs[key] = edit
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("Aceptar")
        buttons.button(QDialogButtonBox.Ok).setObjectName("Primary")
        buttons.button(QDialogButtonBox.Cancel).setText("Cancelar")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)

    def values(self) -> dict[str, str]:
        return {k: e.text().strip() for k, e in self.inputs.items()}


def align_top(layout) -> None:
    layout.setAlignment(Qt.AlignTop)


# --- piezas del asistente guiado ---------------------------------------------------------------

from PySide6.QtWidgets import QFrame, QSizePolicy, QToolButton  # noqa: E402


class HelpCard(QFrame):
    """Recuadro «¿Qué hago aquí?»: la explicación en llano de cada paso, siempre a la vista."""

    def __init__(self, title: str, text: str, kind: str = "HelpCard") -> None:
        super().__init__()
        self.setObjectName(kind)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(4)
        self.title = label(title, "CardTitle")
        self.text = label(text, "CardText")
        self.text.setTextInteractionFlags(Qt.TextSelectableByMouse)
        lay.addWidget(self.title)
        lay.addWidget(self.text)
        self.buttons = QHBoxLayout()
        self.buttons.setContentsMargins(0, 6, 0, 0)
        lay.addLayout(self.buttons)

    def set(self, title: str, text: str, kind: str | None = None) -> None:
        self.title.setText(title)
        self.text.setText(text)
        self.text.setVisible(bool(text))
        if kind:
            self.setObjectName(kind)
            self.style().unpolish(self)
            self.style().polish(self)


class Collapsible(QWidget):
    """Sección plegable: lo que solo hace falta a veces, fuera de la vista hasta que se pide."""

    def __init__(self, title: str, tooltip: str, expanded: bool = False) -> None:
        super().__init__()
        self.setObjectName("Transparent")
        self.toggle = QToolButton()
        self.toggle.setObjectName("Disclosure")
        self.toggle.setText(title)
        self.toggle.setToolTip(tooltip)
        self.toggle.setCheckable(True)
        self.toggle.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.toggle.toggled.connect(self.set_expanded)
        self.content = QWidget()
        self.content.setObjectName("Transparent")
        self.body = QVBoxLayout(self.content)
        self.body.setContentsMargins(18, 4, 0, 4)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)
        lay.addWidget(self.toggle, 0, Qt.AlignLeft)
        lay.addWidget(self.content)
        self.toggle.setChecked(expanded)
        self.set_expanded(expanded)

    def set_expanded(self, on: bool) -> None:
        self.toggle.setArrowType(Qt.DownArrow if on else Qt.RightArrow)
        self.content.setVisible(on)
        if self.toggle.isChecked() != on:
            self.toggle.setChecked(on)


class CheckRow(QFrame):
    """Una comprobación: ✓/✗, qué es, qué significa y, si se puede, un botón para arreglarlo."""

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("CheckRow")
        self.icon = label("", "CheckIcon", wrap=False)
        self.icon.setFixedWidth(22)
        self.icon.setAlignment(Qt.AlignTop | Qt.AlignHCenter)
        self.title = label("", "CheckTitle")
        self.detail = label("", "CardText")
        self.fix = QPushButton()
        self.fix.setVisible(False)
        text = QVBoxLayout()
        text.setSpacing(2)
        text.addWidget(self.title)
        text.addWidget(self.detail)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 8, 12, 8)
        lay.addWidget(self.icon)
        lay.addLayout(text, 1)
        lay.addWidget(self.fix, 0, Qt.AlignVCenter)

    def show_check(self, ok: bool | None, title: str, detail: str) -> None:
        self.icon.setText("…" if ok is None else "✓" if ok else "✗")
        self.icon.setProperty("state", "wait" if ok is None else "ok" if ok else "bad")
        self.icon.style().unpolish(self.icon)
        self.icon.style().polish(self.icon)
        self.title.setText(title)
        self.detail.setText(detail)


def big_button(text: str, tooltip: str, slot=None) -> QPushButton:
    b = button(text, tooltip, "Primary", slot)
    b.setProperty("big", "true")
    b.setMinimumHeight(44)
    return b


def elide_label() -> QLabel:
    """Etiqueta de una línea que nunca ensancha la ventana (el texto largo se recorta)."""
    lab = QLabel("")
    lab.setObjectName("Help")
    lab.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
    return lab
