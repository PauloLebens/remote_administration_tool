"""Terminal: execução de comandos de shell no agente (RF2), com histórico por agente."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeyEvent, QTextCursor
from PySide6.QtWidgets import (
    QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit, QPushButton, QVBoxLayout,
)

from controller.controller import formatar_exec
from controller.ui.abas.base import Aba
from controller.ui.estilo import fonte_dados
from shared.protocol import Acao

SAIDA_MAXIMA = 200_000  # caracteres guardados por agente


class CampoComHistorico(QLineEdit):
    """Campo de comando em que as setas para cima e para baixo percorrem o histórico."""

    def __init__(self) -> None:
        """Começa com o histórico vazio."""
        super().__init__(placeholderText="comando a executar no agente (↑ ↓ histórico)")
        self.historico: list[str] = []
        self._posicao = 0

    def usar_historico(self, historico: list[str]) -> None:
        """Passa a navegar na lista `historico` (a do agente selecionado)."""
        self.historico = historico
        self._posicao = len(historico)

    def lembrar(self, comando: str) -> None:
        """Guarda o comando enviado, sem repetir o último."""
        if not self.historico or self.historico[-1] != comando:
            self.historico.append(comando)
        self._posicao = len(self.historico)

    def keyPressEvent(self, evento: QKeyEvent) -> None:
        """Setas verticais navegam no histórico; o resto é um campo de texto comum."""
        passo = {Qt.Key.Key_Up: -1, Qt.Key.Key_Down: 1}.get(Qt.Key(evento.key()))
        if passo is None:
            super().keyPressEvent(evento)
            return
        self._posicao = max(0, min(len(self.historico), self._posicao + passo))
        self.setText(self.historico[self._posicao] if self._posicao < len(self.historico) else "")


class Terminal(Aba):
    """Envia EXEC e mostra a saída. Cada agente tem a própria saída e o próprio histórico, e
    um comando demorado não impede de enviar outros.
    """

    titulo = "Terminal"

    def __init__(self, janela) -> None:
        """Monta a área de saída e a linha de comando."""
        super().__init__(janela)
        self._saidas: dict[str, str] = {}
        self._historicos: dict[str, list[str]] = {}
        self._rodando: dict[str, int] = {}

        self.saida = QPlainTextEdit(readOnly=True)
        self.saida.setFont(fonte_dados(10))
        self.rotulo_andamento = QLabel(objectName="fraco")
        self.campo = CampoComHistorico()
        self.campo.setFont(fonte_dados(10))
        self.campo.returnPressed.connect(self.executar_comando)
        self.botao = QPushButton("Executar", objectName="principal")
        self.botao.clicked.connect(self.executar_comando)
        self.acoes += [self.campo, self.botao]

        linha = QHBoxLayout()
        linha.addWidget(self.campo, 1)
        linha.addWidget(self.botao)
        layout = QVBoxLayout(self)
        layout.addWidget(self.saida, 1)
        layout.addWidget(self.rotulo_andamento)
        layout.addLayout(linha)

    def ao_mudar_agente(self) -> None:
        """Mostra a saída e o histórico do agente selecionado."""
        nome = self.agente.nome if self.agente else None
        self.campo.usar_historico(self._historicos.setdefault(nome, []) if nome else [])
        self._redesenhar()

    def executar_comando(self) -> None:
        """Envia o comando digitado ao agente selecionado."""
        comando = self.campo.text().strip()
        if not comando or not self.conectado:
            return
        nome = self.agente.nome
        self.campo.lembrar(comando)
        self.campo.clear()
        self._andamento(nome, +1)
        self._escrever(nome, f"> {comando}")

        def concluido(agente: str, resultado: dict[str, Any]) -> None:
            self._andamento(agente, -1)
            self._escrever(agente, formatar_exec(resultado))

        def falhou(agente: str, erro: str) -> None:
            self._andamento(agente, -1)
            self._escrever(agente, f"erro: {erro}")

        self.pedir(
            Acao.EXEC, {"cmd": comando}, concluido, falhou,
            timeout=self.janela.config.timeout_exec,
        )

    def _escrever(self, nome: str, texto: str) -> None:
        """Acrescenta texto à saída de um agente, descartando o começo se ficar grande demais."""
        self._saidas[nome] = (self._saidas.get(nome, "") + texto + "\n")[-SAIDA_MAXIMA:]
        if self.agente is not None and self.agente.nome == nome:
            self._redesenhar()

    def _andamento(self, nome: str, variacao: int) -> None:
        """Conta os comandos em execução de cada agente."""
        self._rodando[nome] = self._rodando.get(nome, 0) + variacao
        self._redesenhar()

    def _redesenhar(self) -> None:
        """Mostra a saída do agente selecionado, rolada até o fim."""
        nome = self.agente.nome if self.agente else None
        texto = self._saidas.get(nome, "")
        if texto != self.saida.toPlainText():
            self.saida.setPlainText(texto)
            self.saida.moveCursor(QTextCursor.MoveOperation.End)
        rodando = self._rodando.get(nome, 0)
        self.rotulo_andamento.setText(f"executando {rodando} comando(s)…" if rodando else "")
