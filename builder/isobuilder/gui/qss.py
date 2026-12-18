"""Todo el aspecto de la GUI: colores y QSS en un solo sitio."""

from pathlib import Path

ASSETS = Path(__file__).resolve().parent / "assets"

# Grises neutros (sin tinte azul); el azul queda solo como color de acento.
BG = "#1a1a1a"
SURFACE = "#242424"
SURFACE_ALT = "#2f2f2f"
BORDER = "#5a5a5a"
TEXT = "#e6e6e6"           # 13.9:1 sobre BG
MUTED = "#a3a3a3"          # 6.15:1 sobre SURFACE, 5.31:1 sobre SURFACE_ALT (medido)
PRIMARY = "#3daee9"           # azul (el acento de Breeze); 6.99:1 sobre BG, 5.37:1 sobre SURFACE_ALT
PRIMARY_TEXT = "#1a1a1a"       # 6.99:1 sobre PRIMARY
PRIMARY_HOVER = "#61bff0"
CHECK_FILL = "#1f7fc4"         # casilla marcada: palomita blanca a 4.29:1, casilla a 3.62:1 sobre SURFACE
DANGER = "#f7768e"
SUCCESS = "#9ece6a"
WARN = "#e0af68"
SCROLL_HANDLE = "#6b6b6b"      # 3.27:1 sobre BG (medido): se ve sin gritar, como en Breeze oscuro
SCROLL_TRACK = "#262626"       # la pista solo asoma con el ratón encima


def build_qss() -> str:
    check = (ASSETS / "check.svg").as_posix()
    return f"""
QWidget {{ background: {BG}; color: {TEXT}; font-size: 13px; }}
QToolTip {{ background: {SURFACE_ALT}; color: {TEXT}; border: 1px solid {BORDER}; padding: 6px; }}

QWidget#Transparent, QWidget#Page, QScrollArea, QScrollArea > QWidget > QWidget {{ background: transparent; }}
QLabel {{ background: transparent; }}
QLabel#PageTitle {{ font-size: 20px; font-weight: 600; color: {PRIMARY}; }}
QLabel#Help {{ color: {MUTED}; }}
QLabel#Section {{ font-weight: 600; color: {PRIMARY}; padding-top: 8px; }}
QLabel#ProjectPath {{ color: {MUTED}; }}
QLabel#Ok {{ color: {SUCCESS}; }}
QLabel#Error {{ color: {DANGER}; }}

QListWidget#Nav {{ background: {SURFACE}; border: none; border-right: 1px solid {BORDER};
                   padding-top: 8px; outline: 0; }}
QListWidget#Nav::item {{ padding: 10px 16px; border-radius: 6px; margin: 2px 8px; }}
QListWidget#Nav::item:selected {{ background: {SURFACE_ALT}; color: {PRIMARY}; }}
QListWidget#Nav::item:hover {{ background: {SURFACE_ALT}; }}

QWidget#TopBar {{ background: {SURFACE}; border-bottom: 1px solid {BORDER}; }}

QLineEdit, QComboBox, QSpinBox, QPlainTextEdit, QListWidget, QTreeWidget {{
    background: {SURFACE}; border: 1px solid {BORDER}; border-radius: 6px; padding: 5px 8px;
    selection-background-color: {PRIMARY}; selection-color: {PRIMARY_TEXT};
}}
QLineEdit:focus, QComboBox:focus, QPlainTextEdit:focus {{ border-color: {PRIMARY}; }}
QComboBox::drop-down {{ border: none; width: 24px; }}
QComboBox QAbstractItemView {{ background: {SURFACE}; border: 1px solid {BORDER}; }}
QPlainTextEdit#Log {{ font-family: "JetBrains Mono", monospace; font-size: 12px; }}
QTreeWidget::item, QListWidget::item {{ padding: 3px; }}
/* Línea a la derecha de cada columna: se ve dónde arrastrar para cambiar el ancho (doble clic
   en ella la ajusta al contenido). */
QHeaderView::section {{ background: {SURFACE_ALT}; color: {MUTED}; border: none;
                        border-right: 1px solid {BORDER}; padding: 5px 8px; }}
QHeaderView::section:last {{ border-right: none; }}
QHeaderView::section:hover {{ color: {TEXT}; }}

QPushButton {{ background: {SURFACE_ALT}; border: 1px solid {BORDER}; border-radius: 6px;
               padding: 7px 16px; }}
QPushButton:hover {{ border-color: {PRIMARY}; }}
QPushButton:disabled {{ color: {MUTED}; border-color: {SURFACE_ALT}; }}
QPushButton#Primary {{ background: {PRIMARY}; color: {PRIMARY_TEXT}; border: none; font-weight: 600; }}
QPushButton#Primary:hover {{ background: {PRIMARY_HOVER}; }}
QPushButton#Primary:disabled {{ background: {SURFACE_ALT}; color: {MUTED}; }}
QPushButton#Danger {{ border-color: {DANGER}; color: {DANGER}; }}
QPushButton#Danger:disabled {{ color: {MUTED}; border-color: {SURFACE_ALT}; }}

QCheckBox, QRadioButton {{ background: transparent; spacing: 8px; }}
QCheckBox::indicator, QRadioButton::indicator {{ width: 16px; height: 16px; background: {SURFACE};
    border: 1px solid {MUTED}; border-radius: 4px; }}
QRadioButton::indicator {{ border-radius: 8px; }}
QCheckBox::indicator:checked {{ background: {CHECK_FILL}; border-color: {CHECK_FILL};
    image: url("{check}"); }}
QCheckBox::indicator:checked:disabled {{ background: {BORDER}; border-color: {BORDER}; }}
QRadioButton::indicator:checked {{ background: {PRIMARY}; border-color: {PRIMARY}; }}
QCheckBox::indicator:hover, QRadioButton::indicator:hover {{ border-color: {PRIMARY}; }}


QLabel#BigTitle {{ font-size: 28px; font-weight: 700; color: {TEXT}; }}
QLabel#Lead {{ font-size: 15px; color: {TEXT}; }}
QLabel#FieldLabel {{ font-size: 14px; font-weight: 600; }}
QLabel#StepNumber {{ font-size: 22px; font-weight: 700; color: {PRIMARY}; }}
QLabel#CardTitle, QLabel#CheckTitle {{ font-weight: 600; font-size: 14px; }}
QLabel#CardText {{ color: {MUTED}; }}
QLabel#CheckIcon {{ font-size: 16px; font-weight: 700; }}
QLabel#CheckIcon[state="ok"] {{ color: {SUCCESS}; }}
QLabel#CheckIcon[state="bad"] {{ color: {DANGER}; }}
QLabel#CheckIcon[state="wait"] {{ color: {MUTED}; }}

QFrame#HelpCard, QFrame#Card, QFrame#SuccessCard, QFrame#ErrorCard, QFrame#WarnCard, QFrame#CheckRow {{
    background: {SURFACE}; border: 1px solid {BORDER}; border-radius: 8px; }}
QFrame#HelpCard {{ border-left: 3px solid {PRIMARY}; }}
QFrame#SuccessCard {{ border-left: 3px solid {SUCCESS}; }}
QFrame#ErrorCard {{ border-left: 3px solid {DANGER}; }}
QFrame#WarnCard {{ border-left: 3px solid {WARN}; }}
QFrame#HelpCard QWidget, QFrame#Card QWidget, QFrame#SuccessCard QWidget, QFrame#ErrorCard QWidget,
QFrame#WarnCard QWidget, QFrame#CheckRow QWidget {{ background: transparent; }}
QFrame#HelpCard QPushButton, QFrame#Card QPushButton, QFrame#SuccessCard QPushButton,
QFrame#ErrorCard QPushButton, QFrame#WarnCard QPushButton, QFrame#CheckRow QPushButton {{
    background: {SURFACE_ALT}; }}
QFrame#SuccessCard QPushButton#Primary, QFrame#Card QPushButton#Primary,
QFrame#WarnCard QPushButton#Primary, QFrame#CheckRow QPushButton#Primary {{ background: {PRIMARY}; }}

QToolButton#Disclosure {{ background: transparent; border: none; color: {PRIMARY}; font-weight: 600;
                          padding: 4px 0; }}
QToolButton#Disclosure:hover {{ color: {PRIMARY_HOVER}; }}

QWidget#Footer {{ background: {SURFACE}; border-top: 1px solid {BORDER}; }}
QLabel#FooterStep {{ color: {MUTED}; }}
QPushButton[big="true"] {{ font-size: 15px; padding: 10px 26px; }}
QListWidget#Steps {{ background: transparent; border: none; }}
QListWidget#Steps::item {{ padding: 4px; }}

QProgressBar {{ background: {SURFACE}; border: 1px solid {BORDER}; border-radius: 6px;
                text-align: center; height: 18px; }}
QProgressBar::chunk {{ background: {PRIMARY}; border-radius: 5px; }}

/* Barras de scroll como las de Breeze (Plasma): sin flechas, pista discreta y una barra
   redondeada y fina que engorda y se pone azul con el ratón encima. */
QScrollBar:vertical {{ background: transparent; width: 12px; margin: 0; border: none; }}
QScrollBar:horizontal {{ background: transparent; height: 12px; margin: 0; border: none; }}
QScrollBar:vertical:hover, QScrollBar:horizontal:hover {{ background: {SCROLL_TRACK}; border-radius: 6px; }}
QScrollBar::handle:vertical {{ background: {SCROLL_HANDLE}; border-radius: 3px; min-height: 36px;
                               margin: 2px 3px; }}
QScrollBar::handle:horizontal {{ background: {SCROLL_HANDLE}; border-radius: 3px; min-width: 36px;
                                 margin: 3px 2px; }}
QScrollBar::handle:vertical:hover {{ background: {PRIMARY}; border-radius: 4px; margin: 2px 2px; }}
QScrollBar::handle:horizontal:hover {{ background: {PRIMARY}; border-radius: 4px; margin: 2px 2px; }}
QScrollBar::handle:pressed {{ background: {PRIMARY_HOVER}; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; border: none; background: none; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: none; }}
QAbstractScrollArea::corner {{ background: transparent; border: none; }}
"""
