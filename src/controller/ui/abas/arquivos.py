"""Arquivos: navegar (RF4), baixar e enviar com SHA-256 conferido (RF5)."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import Qt
from PySide6.QtGui import QShowEvent
from PySide6.QtWidgets import (
    QAbstractItemView, QFileDialog, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QProgressBar,
    QPushButton, QScrollArea, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from controller.controller import _tamanho
from controller.transfer import download, upload
from controller.ui.abas.base import Aba
from controller.ui.estilo import fonte_dados
from shared.protocol import Acao


def juntar_caminho(pasta: str, nome: str) -> str:
    """Caminho de `nome` dentro de `pasta`, com o separador do sistema do agente.

    O controlador pode estar num sistema diferente do agente, então o separador é deduzido
    do caminho que o agente devolveu.
    """
    separador = "\\" if "\\" in pasta and not pasta.startswith("/") else "/"
    return pasta.rstrip("\\/") + separador + nome


class Arquivos(Aba):
    """Explorador do sistema de arquivos do agente, com a lista de transferências."""

    titulo = "Arquivos"
    COLUNAS = ("Nome", "Permissões", "Tamanho", "Modificado (UTC)")

    def __init__(self, janela) -> None:
        """Monta a barra de caminho, a tabela e a área de transferências."""
        super().__init__(janela)
        self._listagens: dict[str, dict[str, Any]] = {}
        self._conexoes: dict[str, int] = {}
        # os diálogos de arquivo ficam em atributos para os testes trocarem
        self.escolher_destino: Callable[[str], str] = self._perguntar_destino
        self.escolher_origem: Callable[[], str] = self._perguntar_origem

        self.botao_subir = QPushButton("↑ Subir")
        self.botao_subir.clicked.connect(self.subir)
        self.campo_caminho = QLineEdit()
        self.campo_caminho.setFont(fonte_dados(10))
        self.campo_caminho.returnPressed.connect(self.listar_digitado)
        self.botao_listar = QPushButton("Listar")
        self.botao_listar.clicked.connect(self.listar_digitado)
        self.botao_baixar = QPushButton("Baixar")
        self.botao_baixar.clicked.connect(self.baixar)
        self.botao_enviar = QPushButton("Enviar arquivo", objectName="principal")
        self.botao_enviar.clicked.connect(self.enviar)
        self.acoes += [self.botao_subir, self.campo_caminho, self.botao_listar,
                       self.botao_baixar, self.botao_enviar]
        barra = QHBoxLayout()
        barra.addWidget(self.botao_subir)
        barra.addWidget(self.campo_caminho, 1)
        for botao in (self.botao_listar, self.botao_baixar, self.botao_enviar):
            barra.addWidget(botao)

        self.tabela = QTableWidget(0, len(self.COLUNAS))
        self.tabela.setHorizontalHeaderLabels(self.COLUNAS)
        self.tabela.verticalHeader().hide()
        self.tabela.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tabela.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tabela.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        cabecalho = self.tabela.horizontalHeader()
        cabecalho.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        cabecalho.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tabela.cellDoubleClicked.connect(lambda linha, _: self.abrir(linha))
        self.rotulo_resumo = QLabel(objectName="fraco")

        conteudo = QWidget()
        self.transferencias = QVBoxLayout(conteudo)
        self.transferencias.addStretch()
        rolagem = QScrollArea(widgetResizable=True)
        rolagem.setWidget(conteudo)
        rolagem.setFixedHeight(130)

        layout = QVBoxLayout(self)
        layout.addLayout(barra)
        layout.addWidget(self.tabela, 1)
        layout.addWidget(self.rotulo_resumo)
        layout.addWidget(QLabel("Transferências", objectName="fraco"))
        layout.addWidget(rolagem)

    # --- navegação -------------------------------------------------------

    def ao_mudar_agente(self) -> None:
        """Mostra a última pasta vista do agente selecionado."""
        listagem = self._listagens.get(self.agente.nome) if self.agente else None
        self._preencher(listagem)
        if self.isVisible():
            self._carregar_se_preciso()

    def showEvent(self, evento: QShowEvent) -> None:
        """Lista a pasta inicial só quando a aba é aberta."""
        super().showEvent(evento)
        self._carregar_se_preciso()

    def _carregar_se_preciso(self) -> None:
        """Numa conexão ainda não listada, pede a pasta inicial do agente."""
        if self.conectado and self._conexoes.get(self.agente.nome) != id(self.agente.conn):
            self._conexoes[self.agente.nome] = id(self.agente.conn)
            self.listar(".")

    def listar(self, caminho: str) -> None:
        """Pede o LS de `caminho`."""
        self.pedir(Acao.LS, {"caminho": caminho}, self._listado)

    def listar_digitado(self) -> None:
        """Lista o caminho escrito no campo."""
        self.listar(self.campo_caminho.text().strip() or ".")

    def subir(self) -> None:
        """Vai para a pasta de cima, se houver."""
        listagem = self._listagem()
        if listagem and listagem["pai"]:
            self.listar(listagem["pai"])

    def abrir(self, linha: int) -> None:
        """Duplo clique: entra numa pasta ou baixa um arquivo."""
        entrada = self._entrada(linha)
        listagem = self._listagem()
        if entrada is None or not listagem["e_diretorio"]:
            return
        if entrada.get("tipo") in ("dir", "link"):
            self.listar(juntar_caminho(listagem["caminho"], entrada["nome"]))
        else:
            self.baixar()

    def _listado(self, nome: str, listagem: dict[str, Any]) -> None:
        """Guarda a listagem e mostra se o agente dela ainda está selecionado."""
        self._listagens[nome] = listagem
        if self.agente is not None and self.agente.nome == nome:
            self.janela.faixa_erro.hide()
            self._preencher(listagem)

    def _listagem(self) -> dict[str, Any] | None:
        """A listagem mostrada agora."""
        return self._listagens.get(self.agente.nome) if self.agente else None

    def _entrada(self, linha: int) -> dict[str, Any] | None:
        """A entrada da listagem que está na linha `linha` da tabela."""
        listagem = self._listagem()
        if listagem is None or not 0 <= linha < len(listagem["entradas"]):
            return None
        return listagem["entradas"][linha]

    def _preencher(self, listagem: dict[str, Any] | None) -> None:
        """Desenha a tabela; com None, deixa vazia."""
        self.tabela.setRowCount(0)
        if listagem is None:
            self.campo_caminho.clear()
            self.rotulo_resumo.clear()
            return
        self.campo_caminho.setText(listagem["caminho"])
        self.tabela.setRowCount(len(listagem["entradas"]))
        for linha, e in enumerate(listagem["entradas"]):
            nome = e["nome"] + ("/" if e.get("tipo") == "dir" else "")
            if "erro" in e:
                valores = (nome, "?", "?", e["erro"])
            else:
                valores = (nome, e["permissoes"], _tamanho(e["tamanho"]), e["modificado"][:19].replace("T", " "))
            for coluna, valor in enumerate(valores):
                item = QTableWidgetItem(valor)
                if coluna == 2:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.tabela.setItem(linha, coluna, item)
        cortada = " (listagem cortada)" if listagem["truncado"] else ""
        self.rotulo_resumo.setText(f"{len(listagem['entradas'])} item(ns){cortada}")

    # --- transferências --------------------------------------------------

    def _perguntar_destino(self, nome: str) -> str:
        """Diálogo "salvar como" na máquina do operador (já confirma a sobrescrita)."""
        inicial = str(Path(self.janela.config.pasta_downloads) / nome)
        return QFileDialog.getSaveFileName(self, "Salvar como", inicial)[0]

    def _perguntar_origem(self) -> str:
        """Diálogo para escolher o arquivo a enviar."""
        return QFileDialog.getOpenFileName(self, "Enviar arquivo")[0]

    def baixar(self) -> None:
        """Baixa o arquivo selecionado."""
        listagem, entrada = self._listagem(), self._entrada(self.tabela.currentRow())
        if not self.conectado or entrada is None or entrada.get("tipo") == "dir":
            self.janela.mostrar_erro("Selecione um arquivo para baixar.")
            return
        remoto = (
            juntar_caminho(listagem["caminho"], entrada["nome"])
            if listagem["e_diretorio"] else listagem["caminho"]
        )
        destino = self.escolher_destino(entrada["nome"])
        if not destino:
            return
        conn = self.agente.conn
        self._transferir(
            f"{self.agente.nome}: baixar {entrada['nome']}",
            lambda progresso: download(conn, remoto, destino, sobrescrever=True, progresso=progresso),
        )

    def enviar(self) -> None:
        """Envia um arquivo para a pasta mostrada, perguntando antes de sobrescrever."""
        listagem = self._listagem()
        if not self.conectado or listagem is None or not listagem["e_diretorio"]:
            self.janela.mostrar_erro("Abra uma pasta do agente antes de enviar.")
            return
        origem = self.escolher_origem()
        if not origem:
            return
        nome = Path(origem).name
        existe = any(e["nome"] == nome for e in listagem["entradas"])
        if existe and not self.janela.confirmar(
            "Sobrescrever", f"{nome} já existe em {listagem['caminho']} ({self.agente.nome}). Sobrescrever?"
        ):
            return
        conn, agente, pasta = self.agente.conn, self.agente.nome, listagem["caminho"]
        remoto = juntar_caminho(pasta, nome)

        def atualizar() -> None:
            if self.agente is not None and self.agente.nome == agente:
                self.listar(pasta)

        self._transferir(
            f"{agente}: enviar {nome}",
            lambda progresso: upload(conn, origem, remoto, sobrescrever=existe, progresso=progresso),
            atualizar,
        )

    def _transferir(
        self,
        descricao: str,
        transferencia: Callable[[Callable[[int, int], None]], dict[str, Any]],
        depois: Callable[[], None] | None = None,
    ) -> None:
        """Roda a transferência em segundo plano, com uma barra de progresso própria."""
        rotulo = QLabel(descricao, wordWrap=True)
        barra = QProgressBar(textVisible=False)
        self.transferencias.insertWidget(0, barra)
        self.transferencias.insertWidget(0, rotulo)
        ultimo = [-1]

        def progresso(feito: int, total: int) -> None:  # roda na thread da transferência
            pct = 100 if total == 0 else feito * 100 // total
            if pct != ultimo[0]:
                ultimo[0] = pct
                self.janela.ponte.na_interface(barra.setValue, pct)

        def concluida(r: dict[str, Any]) -> None:
            barra.setValue(100)
            rotulo.setText(f"{descricao}: concluído ({_tamanho(r['tamanho'])}, SHA-256 conferido)")
            if depois is not None:
                depois()

        def falhou(exc: Exception) -> None:
            rotulo.setText(f"{descricao}: erro: {exc}")

        self.janela.ponte.em_segundo_plano(lambda: transferencia(progresso), concluida, falhou)
