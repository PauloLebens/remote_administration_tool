"""Paleta, fontes e folha de estilo (QSS) da interface do controlador."""

from __future__ import annotations

from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication

FUNDO = "#0F172A"
BARRA = "#1E293B"
CARTAO = "#1B2336"
APAGADO = "#272F42"
BORDA = "#475569"
LINHA = "#2E3A52"
TEXTO = "#F8FAFC"
TEXTO_FRACO = "#94A3B8"
DESTAQUE = "#22C55E"
ERRO = "#EF4444"
AVISO_DO_AGENTE = "#B00020"  # o mesmo vermelho da janela do agente (agent/ui/indicador.py)

# A primeira família instalada vale; sem Fira, usa as fontes do sistema.
FONTES_TEXTO = ["Fira Sans", "Segoe UI", "Helvetica Neue", "sans-serif"]
FONTES_DADOS = ["Fira Code", "Cascadia Mono", "Consolas", "Menlo", "monospace"]

QSS = f"""
QWidget {{ background: {FUNDO}; color: {TEXTO}; }}
QToolTip {{ background: {CARTAO}; color: {TEXTO}; border: 1px solid {BORDA}; }}
QLabel {{ background: transparent; }}
QLabel#fraco {{ color: {TEXTO_FRACO}; }}
QLabel#titulo {{ font-size: 16px; font-weight: bold; }}
QFrame#barra, QFrame#barra QWidget {{ background: {BARRA}; }}
QFrame#lateral, QFrame#lateral QLabel {{ background: {CARTAO}; }}
QFrame#cartao {{ background: {CARTAO}; border: 1px solid {LINHA}; border-radius: 10px; }}
QFrame#cartao QLabel, QFrame#cartao QCheckBox {{ background: transparent; border: none; }}
QLabel#selo {{ color: {DESTAQUE}; border: 1px solid {DESTAQUE}; border-radius: 9px; padding: 2px 9px; }}
QLabel#erro {{ background: #3b1620; color: #FECACA; border: 1px solid {ERRO}; border-radius: 6px; padding: 8px 12px; }}
QLabel#agente_aviso, QFrame#cartao QLabel#agente_aviso {{ background: {AVISO_DO_AGENTE}; color: white; font-weight: bold; padding: 10px; border-radius: 6px; }}
QPushButton {{ background: #334155; border: 1px solid {BORDA}; border-radius: 6px; padding: 6px 14px; }}
QPushButton:hover {{ background: #3f4e66; }}
QPushButton:disabled {{ color: #64748b; border-color: {LINHA}; background: {APAGADO}; }}
QPushButton#principal {{ background: {DESTAQUE}; border-color: {DESTAQUE}; color: {FUNDO}; font-weight: bold; }}
QPushButton#principal:disabled {{ background: #1f6f43; color: #0b2a1a; }}
QPushButton#perigo {{ background: {ERRO}; border-color: {ERRO}; color: black; font-weight: bold; }}
QPushButton#perigo:disabled {{ background: #5b2630; color: #2b0b10; }}
QLineEdit, QSpinBox, QComboBox {{ background: {FUNDO}; border: 1px solid {BORDA}; border-radius: 6px; padding: 5px 8px; }}
QLineEdit:focus, QSpinBox:focus {{ border-color: {DESTAQUE}; }}
QPlainTextEdit, QListWidget, QTableWidget {{ background: {FUNDO}; border: 1px solid {LINHA}; border-radius: 8px; }}
QListWidget::item {{ border: 1px solid {LINHA}; border-radius: 8px; padding: 8px; margin: 3px; }}
QListWidget::item:selected {{ border-color: {DESTAQUE}; background: #12301f; color: {TEXTO}; }}
QHeaderView::section {{ background: {CARTAO}; color: {TEXTO_FRACO}; border: none; border-bottom: 1px solid {LINHA}; padding: 6px; }}
QTableWidget::item:selected {{ background: #1f3a5f; color: {TEXTO}; }}
QTabWidget::pane {{ border: none; border-top: 1px solid {LINHA}; }}
QTabBar::tab {{ background: transparent; color: {TEXTO_FRACO}; padding: 9px 14px; border-bottom: 2px solid transparent; }}
QTabBar::tab:selected {{ color: {TEXTO}; border-bottom-color: {DESTAQUE}; }}
QProgressBar {{ background: {APAGADO}; border: none; border-radius: 4px; height: 8px; text-align: center; }}
QProgressBar::chunk {{ background: {DESTAQUE}; border-radius: 4px; }}
"""


def fonte_dados(tamanho: int = 10) -> QFont:
    """Fonte monoespaçada, para dados: saídas, caminhos e impressões digitais."""
    fonte = QFont()
    fonte.setFamilies(FONTES_DADOS)
    fonte.setStyleHint(QFont.StyleHint.Monospace)
    fonte.setPointSize(tamanho)
    return fonte


def aplicar(app: QApplication) -> None:
    """Aplica a fonte de texto e a folha de estilo ao programa inteiro."""
    fonte = QFont()
    fonte.setFamilies(FONTES_TEXTO)
    fonte.setPointSize(10)
    app.setFont(fonte)
    app.setStyleSheet(QSS)
