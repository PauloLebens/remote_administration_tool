"""Tela remota: por enquanto o painel de mouse e teclado (RF6 a RF8).

A captura de tela (RF9/RF10) ainda não existe no agente, e a aba avisa disso. A entrada é
enviada só por ação explícita nos controles desta janela: não há captura do teclado nem do
mouse do operador (ver DT-02). No registro da aba, o texto digitado aparece só como
contagem de caracteres (Seção 3).
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QThreadPool
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit,
    QPushButton, QSpinBox, QVBoxLayout,
)

from controller.controller import _resultado
from controller.ui.abas.base import Aba, cartao
from controller.ui.estilo import fonte_dados
from shared.protocol import Acao

SEM_CAPTURA = (
    "Captura de tela indisponível neste agente. Use o painel abaixo para controlar o mouse "
    "e o teclado e acompanhe o resultado na tela da máquina do agente."
)
COMBINACOES = ("ctrl c", "ctrl v", "ctrl a", "alt tab", "enter", "esc", "tab", "win")
LINHAS_DE_ROLAGEM = 3


def descrever_entrada(acao: str, args: dict[str, Any]) -> str:
    """Uma entrada enviada em uma linha, sem revelar o texto digitado."""
    if acao == Acao.KEY:
        if "texto" in args:
            return f"digitar ({len(args['texto'])} caracteres)"
        return "teclas " + "+".join(args["combo"])
    if acao == Acao.MOUSE_MOVE:
        return f"mover {'para' if args['abs'] else 'em'} ({args['x']}, {args['y']})"
    if acao == Acao.MOUSE_CLICK:
        return f"clique {'duplo ' if args['duplo'] else ''}{args['botao']}"
    return f"rolar dy={args['dy']}"


class TelaRemota(Aba):
    """Controles de mouse e teclado do agente selecionado."""

    titulo = "Tela remota"

    def __init__(self, janela) -> None:
        """Monta o aviso, os cartões de mouse e teclado e o registro das entradas."""
        super().__init__(janela)
        # Uma única thread: a ordem importa (mover, depois clicar, depois digitar).
        self._fila = QThreadPool(self)
        self._fila.setMaxThreadCount(1)

        aviso = QLabel(SEM_CAPTURA, objectName="erro", wordWrap=True)

        mouse, dentro_mouse = cartao("Mouse")
        self.campo_x = QSpinBox(minimum=-32768, maximum=32767, prefix="x ")
        self.campo_y = QSpinBox(minimum=-32768, maximum=32767, prefix="y ")
        posicao = QHBoxLayout()
        posicao.addWidget(self.campo_x)
        posicao.addWidget(self.campo_y)
        dentro_mouse.addLayout(posicao)
        self.botao_absoluto = self._botao("Mover (absoluto)", lambda: self.mover(True))
        self.botao_relativo = self._botao("Mover (relativo)", lambda: self.mover(False))
        movimento = QHBoxLayout()
        movimento.addWidget(self.botao_absoluto)
        movimento.addWidget(self.botao_relativo)
        dentro_mouse.addLayout(movimento)
        self.escolha_botao = QComboBox()
        for rotulo, valor in (("Esquerdo", "esq"), ("Meio", "meio"), ("Direito", "dir")):
            self.escolha_botao.addItem(rotulo, valor)
        self.caixa_duplo = QCheckBox("Duplo")
        self.botao_clicar = self._botao("Clicar", self.clicar, principal=True)
        clique = QHBoxLayout()
        for widget in (self.escolha_botao, self.caixa_duplo, self.botao_clicar):
            clique.addWidget(widget)
        dentro_mouse.addLayout(clique)
        self.botao_subir = self._botao("Rolar ↑", lambda: self.rolar(LINHAS_DE_ROLAGEM))
        self.botao_descer = self._botao("Rolar ↓", lambda: self.rolar(-LINHAS_DE_ROLAGEM))
        rolagem = QHBoxLayout()
        rolagem.addWidget(self.botao_subir)
        rolagem.addWidget(self.botao_descer)
        dentro_mouse.addLayout(rolagem)
        self.rotulo_cursor = QLabel("cursor: ?", objectName="fraco")
        dentro_mouse.addWidget(self.rotulo_cursor)
        dentro_mouse.addStretch()
        self.acoes += [self.campo_x, self.campo_y, self.escolha_botao, self.caixa_duplo]

        teclado, dentro_teclado = cartao("Teclado")
        self.campo_texto = QLineEdit(placeholderText="texto a digitar no agente", maxLength=1000)
        self.campo_texto.returnPressed.connect(self.digitar)
        self.botao_digitar = self._botao("Digitar", self.digitar, principal=True)
        texto = QHBoxLayout()
        texto.addWidget(self.campo_texto, 1)
        texto.addWidget(self.botao_digitar)
        dentro_teclado.addLayout(texto)
        atalhos = QGridLayout()
        self.botoes_combo = {}
        for indice, combinacao in enumerate(COMBINACOES):
            botao = self._botao(
                combinacao.replace(" ", "+"), lambda c=combinacao: self.combinar(c.split())
            )
            self.botoes_combo[combinacao] = botao
            atalhos.addWidget(botao, indice // 4, indice % 4)
        dentro_teclado.addLayout(atalhos)
        self.campo_combo = QLineEdit(placeholderText="outra combinação, ex.: ctrl shift esc")
        self.campo_combo.returnPressed.connect(self.combinar_digitada)
        self.botao_combo = self._botao("Enviar teclas", self.combinar_digitada)
        outra = QHBoxLayout()
        outra.addWidget(self.campo_combo, 1)
        outra.addWidget(self.botao_combo)
        dentro_teclado.addLayout(outra)
        dentro_teclado.addStretch()
        self.acoes += [self.campo_texto, self.campo_combo]

        enviado, dentro_enviado = cartao("Entrada enviada")
        self.registro = QPlainTextEdit(readOnly=True, maximumBlockCount=500)
        self.registro.setFont(fonte_dados(9))
        dentro_enviado.addWidget(self.registro)

        cartoes = QHBoxLayout()
        cartoes.addWidget(mouse, 1)
        cartoes.addWidget(teclado, 1)
        layout = QVBoxLayout(self)
        layout.addWidget(aviso)
        layout.addLayout(cartoes)
        layout.addWidget(enviado, 1)

    def _botao(self, texto: str, acao, principal: bool = False) -> QPushButton:
        """Um botão que só vale conectado."""
        botao = QPushButton(texto, objectName="principal" if principal else "")
        botao.clicked.connect(lambda _=False: acao())
        self.acoes.append(botao)
        return botao

    def mover(self, absoluto: bool) -> None:
        """Move o cursor do agente para (x, y) ou desloca por (x, y)."""
        self.enviar(Acao.MOUSE_MOVE, {"x": self.campo_x.value(), "y": self.campo_y.value(), "abs": absoluto})

    def clicar(self) -> None:
        """Clica na posição atual do cursor do agente."""
        self.enviar(Acao.MOUSE_CLICK, {
            "botao": self.escolha_botao.currentData(), "duplo": self.caixa_duplo.isChecked(),
        })

    def rolar(self, dy: int) -> None:
        """Rola a roda do mouse (dy positivo sobe)."""
        self.enviar(Acao.MOUSE_SCROLL, {"dy": dy, "dx": 0})

    def digitar(self) -> None:
        """Digita no agente o texto do campo e o limpa."""
        texto = self.campo_texto.text()
        if texto and self.conectado:
            self.campo_texto.clear()
            self.enviar(Acao.KEY, {"texto": texto})

    def combinar(self, teclas: list[str]) -> None:
        """Pressiona as teclas juntas no agente."""
        self.enviar(Acao.KEY, {"combo": teclas})

    def combinar_digitada(self) -> None:
        """Envia a combinação escrita no campo, separada por espaços ou `+`."""
        teclas = self.campo_combo.text().replace("+", " ").split()
        if teclas:
            self.combinar(teclas)

    def enviar(self, acao: str, args: dict[str, Any]) -> None:
        """Envia uma entrada ao agente, na ordem dos cliques, e registra o desfecho."""
        if not self.conectado:
            return
        agente = self.agente
        descricao = f"{agente.nome}: {descrever_entrada(acao, args)}"

        def pedir() -> None:  # roda na thread única da fila
            try:
                resultado = _resultado(agente.conn.request(acao, args))
            except Exception as exc:
                self.janela.ponte.na_interface(self.registro.appendPlainText, f"{descricao} — erro: {exc}")
                return
            self.janela.ponte.na_interface(self._enviada, acao, descricao, resultado)

        self._fila.start(pedir)

    def _enviada(self, acao: str, descricao: str, resultado: dict[str, Any]) -> None:
        """Anota a entrada aceita pelo agente e a posição do cursor, quando ele a informa."""
        self.registro.appendPlainText(f"{descricao} — ok")
        if acao == Acao.MOUSE_MOVE:
            self.rotulo_cursor.setText(f"cursor: ({resultado['x']}, {resultado['y']})")
