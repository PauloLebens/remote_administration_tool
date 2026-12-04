"""Processos: listar com filtro e encerrar por PID, com confirmação (RF11)."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtGui import QShowEvent
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QPushButton,
    QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from controller.controller import _tamanho
from controller.ui.abas.base import Aba
from shared.protocol import Acao

LIMITE = 5000


def filtrar_processos(processos: list[dict[str, Any]], termo: str) -> list[dict[str, Any]]:
    """Os processos cujo nome ou usuário contém `termo`, ou cujo PID é exatamente ele."""
    termo = termo.strip().casefold()
    if not termo:
        return processos
    return [
        p for p in processos
        if str(p["pid"]) == termo
        or any(termo in (p[campo] or "").casefold() for campo in ("nome", "usuario"))
    ]


class _Numero(QTableWidgetItem):
    """Célula que ordena pelo número, e não pelo texto mostrado."""

    def __init__(self, texto: str, valor: float) -> None:
        super().__init__(texto)
        self.valor = valor
        self.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

    def __lt__(self, outro: QTableWidgetItem) -> bool:
        """Comparação usada pela ordenação da tabela."""
        return self.valor < getattr(outro, "valor", 0)


class Processos(Aba):
    """Tabela de processos do agente selecionado."""

    titulo = "Processos"
    COLUNAS = ("PID", "Nome", "Usuário", "CPU %", "Memória")

    def __init__(self, janela) -> None:
        """Monta o filtro, os botões e a tabela."""
        super().__init__(janela)
        self._listas: dict[str, dict[str, Any]] = {}
        self._conexoes: dict[str, int] = {}

        self.campo_filtro = QLineEdit(placeholderText="Filtrar por nome, usuário ou PID")
        self.campo_filtro.textChanged.connect(lambda _: self._preencher())
        self.botao_atualizar = QPushButton("Atualizar")
        self.botao_atualizar.clicked.connect(self.atualizar)
        self.caixa_forcar = QCheckBox("Forçar")
        self.botao_encerrar = QPushButton("Encerrar processo", objectName="perigo")
        self.botao_encerrar.clicked.connect(self.encerrar)
        self.acoes += [self.botao_atualizar, self.caixa_forcar]
        barra = QHBoxLayout()
        barra.addWidget(self.campo_filtro, 1)
        for widget in (self.botao_atualizar, self.caixa_forcar, self.botao_encerrar):
            barra.addWidget(widget)

        self.tabela = QTableWidget(0, len(self.COLUNAS))
        self.tabela.setHorizontalHeaderLabels(self.COLUNAS)
        self.tabela.verticalHeader().hide()
        self.tabela.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tabela.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tabela.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        cabecalho = self.tabela.horizontalHeader()
        cabecalho.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        cabecalho.setSortIndicator(3, Qt.SortOrder.DescendingOrder)
        self.tabela.setColumnWidth(2, 220)
        self.tabela.itemSelectionChanged.connect(self._habilitar_encerrar)
        self.rotulo_resumo = QLabel(objectName="fraco")

        layout = QVBoxLayout(self)
        layout.addLayout(barra)
        layout.addWidget(self.tabela, 1)
        layout.addWidget(self.rotulo_resumo)
        self._habilitar_encerrar()

    def ao_mudar_agente(self) -> None:
        """Mostra a última lista do agente selecionado."""
        self._preencher()
        if self.isVisible():
            self._carregar_se_preciso()

    def showEvent(self, evento: QShowEvent) -> None:
        """Pede a lista só quando a aba é aberta: o PS custa caro no agente."""
        super().showEvent(evento)
        self._carregar_se_preciso()

    def _carregar_se_preciso(self) -> None:
        """Numa conexão ainda não listada, pede o PS."""
        if self.conectado and self._conexoes.get(self.agente.nome) != id(self.agente.conn):
            self.atualizar()

    def atualizar(self) -> None:
        """Pede a lista de processos."""
        if not self.conectado:
            return
        self._conexoes[self.agente.nome] = id(self.agente.conn)
        self.rotulo_resumo.setText("listando processos…")
        self.pedir(Acao.PS, {"limite": LIMITE}, self._listado)

    def _listado(self, nome: str, resultado: dict[str, Any]) -> None:
        """Guarda a lista e mostra se o agente dela ainda está selecionado."""
        self._listas[nome] = resultado
        if self.agente is not None and self.agente.nome == nome:
            self._preencher()

    def _preencher(self) -> None:
        """Desenha a tabela com o filtro atual, mantendo o processo selecionado."""
        selecionado = self.pid_selecionado()
        lista = self._listas.get(self.agente.nome) if self.agente else None
        self.tabela.setSortingEnabled(False)  # senão as linhas se movem durante o preenchimento
        self.tabela.setRowCount(0)
        if lista is None:
            self.rotulo_resumo.clear()
            self._habilitar_encerrar()
            return
        visiveis = filtrar_processos(lista["processos"], self.campo_filtro.text())
        self.tabela.setRowCount(len(visiveis))
        for linha, p in enumerate(visiveis):
            do_agente = p["pid"] == lista["pid_agente"]
            cpu, memoria = p["cpu_percentual"], p["memoria_rss"]
            celulas = (
                _Numero(str(p["pid"]), p["pid"]),
                QTableWidgetItem((p["nome"] or "?") + ("   (este é o agente)" if do_agente else "")),
                QTableWidgetItem(p["usuario"] or "?"),
                _Numero("?" if cpu is None else f"{cpu:.1f}", -1 if cpu is None else cpu),
                _Numero("?" if memoria is None else _tamanho(memoria), -1 if memoria is None else memoria),
            )
            for coluna, celula in enumerate(celulas):
                self.tabela.setItem(linha, coluna, celula)
        self.tabela.setSortingEnabled(True)
        if selecionado is not None:
            self.selecionar_pid(selecionado)
        cortada = " (lista cortada)" if lista["truncado"] else ""
        self.rotulo_resumo.setText(f"{len(visiveis)} de {lista['total']} processo(s){cortada}")
        self._habilitar_encerrar()

    def pid_selecionado(self) -> int | None:
        """O PID da linha selecionada, ou None."""
        linhas = self.tabela.selectionModel().selectedRows()
        return self.tabela.item(linhas[0].row(), 0).valor if linhas else None

    def selecionar_pid(self, pid: int) -> bool:
        """Seleciona a linha do processo `pid`, se estiver visível."""
        for linha in range(self.tabela.rowCount()):
            if self.tabela.item(linha, 0).valor == pid:
                self.tabela.selectRow(linha)
                return True
        return False

    def _habilitar_encerrar(self) -> None:
        """O botão só vale com um processo selecionado que não seja o próprio agente."""
        lista = self._listas.get(self.agente.nome) if self.agente else None
        pid = self.pid_selecionado()
        self.botao_encerrar.setEnabled(
            self.conectado and pid is not None and lista is not None and pid != lista["pid_agente"]
        )

    def encerrar(self) -> None:
        """Confirma com o operador e envia o KILL do processo selecionado."""
        pid = self.pid_selecionado()
        if pid is None or not self.botao_encerrar.isEnabled():
            return
        lista = self._listas[self.agente.nome]
        processo = next(p for p in lista["processos"] if p["pid"] == pid)
        forcar = self.caixa_forcar.isChecked()
        titulo = "Encerrar à força" if forcar else "Encerrar"
        pergunta = f"{titulo} o PID {pid} ({processo['nome'] or 'nome desconhecido'}) em {self.agente.nome}?"
        if not self.janela.confirmar(titulo, pergunta):
            return

        def concluido(nome: str, r: dict[str, Any]) -> None:
            if r["encerrado"]:
                texto = f"{nome}: PID {r['pid']} ({r['nome']}) encerrado."
            else:
                texto = f"{nome}: PID {r['pid']} ({r['nome']}) não terminou a tempo; marque Forçar."
            self.janela.statusBar().showMessage(texto, 8000)
            if self.agente is not None and self.agente.nome == nome:
                self.atualizar()

        self.pedir(Acao.KILL, {"pid": pid, "forcar": forcar}, concluido)
