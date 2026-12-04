"""Janela principal do controlador: barra superior, lista de agentes, abas e registro."""

from __future__ import annotations

import logging
import os
import time
from typing import Callable

from PySide6.QtCore import Qt, QTimer, Slot
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QMainWindow, QPlainTextEdit,
    QPushButton, QSplitter, QStackedWidget, QTabWidget, QVBoxLayout, QWidget,
)

from controller.confianca import AgentesConhecidos, Verificador, VerificadorFixo
from controller.gerenciador import CONECTADO, Agente, Gerenciador
from controller.ui import dialogos
from controller.ui.abas import ABAS
from controller.ui.estilo import DESTAQUE, ERRO, TEXTO_FRACO, fonte_dados
from controller.ui.ponte import Ponte
from shared.auth import SECRET_ENV
from shared.config import ControllerConfig, separar_endereco
from shared.protocol import Acao

INTERVALO_LATENCIA_MS = 15_000  # cada medida é um ECHO, que aparece no log do agente
ENDERECO = Qt.ItemDataRole.UserRole  # dado de um item da lista ainda não conectado


class _RegistroNaTela(logging.Handler):
    """Leva cada linha do log do controlador para o painel de registro."""

    def __init__(self, ponte: Ponte) -> None:
        """Usa o sinal `registro` da ponte, que cruza threads com segurança."""
        super().__init__()
        self._ponte = ponte
        self.setFormatter(logging.Formatter("%(asctime)s  %(levelname)s  %(message)s", "%H:%M:%S"))

    def emit(self, record: logging.LogRecord) -> None:
        """Chamada pela biblioteca de log, de qualquer thread."""
        self._ponte.na_interface(self._ponte.registro.emit, self.format(record))


class JanelaControlador(QMainWindow):
    """Mostra os agentes e as funções do selecionado. Toda a rede passa pela Ponte."""

    def __init__(
        self,
        config: ControllerConfig,
        *,
        log: logging.Logger | None = None,
        verificador: Verificador | None = None,
        confirmar: Callable[[str, str], bool] | None = None,
    ) -> None:
        """Sem `verificador`, vale a regra da CLI: impressão digital fixada na configuração
        ou agentes conhecidos, perguntando em um diálogo pelos novos. `confirmar` substitui
        o diálogo de confirmação (usado nos testes).
        """
        super().__init__()
        self.config = config
        self.log = log or logging.getLogger("controlador")
        self.confirmar = confirmar or (lambda titulo, texto: dialogos.confirmar(self, titulo, texto))
        self.ponte = Ponte(self)
        self.gerenciador = Gerenciador(
            verificador=verificador or self._criar_verificador(), config=config, log=self.log
        )
        self.selecionado: str | None = None
        self._segredo = os.environ.get(SECRET_ENV, "")  # só em memória
        self._fechada = False
        self._medindo = False

        self.setWindowTitle("RAT Controlador — Trabalho de SO")
        self.resize(1180, 760)
        self._montar()

        self._registro = _RegistroNaTela(self.ponte)
        self.log.addHandler(self._registro)
        self.ponte.registro.connect(self._escrever_registro)
        self.ponte.agente_desconectou.connect(self._agente_caiu)
        self.ponte.ouvir(self.gerenciador)
        self._relogio = QTimer(self, interval=INTERVALO_LATENCIA_MS)
        self._relogio.timeout.connect(self.medir_latencia)
        self._relogio.start()
        self.atualizar_lista()
        self._mostrar_selecionado()

    # --- montagem --------------------------------------------------------

    def _montar(self) -> None:
        """Cria os widgets: barra no topo, lista à esquerda, abas no centro, registro embaixo."""
        barra = QFrame(objectName="barra")
        linha = QHBoxLayout(barra)
        linha.addWidget(QLabel("RAT Controlador", objectName="titulo"))
        linha.addStretch()
        self.rotulo_sessao = QLabel(objectName="fraco")
        self.selo_tls = QLabel("TLS 1.3", objectName="selo")
        self.rotulo_latencia = QLabel(objectName="fraco")
        self.botao_desconectar = QPushButton("Desconectar")
        self.botao_desconectar.clicked.connect(self.desconectar_selecionado)
        for widget in (self.rotulo_sessao, self.selo_tls, self.rotulo_latencia, self.botao_desconectar):
            linha.addWidget(widget)

        lateral = QFrame(objectName="lateral")
        coluna = QVBoxLayout(lateral)
        topo = QHBoxLayout()
        topo.addWidget(QLabel("Agentes", objectName="fraco"))
        topo.addStretch()
        botao_novo = QPushButton("+ Novo", objectName="principal")
        botao_novo.clicked.connect(lambda: self.abrir_conexao())
        topo.addWidget(botao_novo)
        coluna.addLayout(topo)
        self.lista = QListWidget()
        self.lista.currentItemChanged.connect(self._item_escolhido)
        self.lista.itemDoubleClicked.connect(self._item_ativado)
        coluna.addWidget(self.lista)
        coluna.addWidget(QLabel("Duplo clique reconecta.", objectName="fraco"))

        self.faixa_erro = QLabel(objectName="erro", wordWrap=True)
        self.faixa_erro.hide()
        vazio = QWidget()
        centro_vazio = QVBoxLayout(vazio)
        centro_vazio.addStretch()
        centro_vazio.addWidget(QLabel("Nenhum agente selecionado", objectName="titulo"),
                               alignment=Qt.AlignmentFlag.AlignCenter)
        botao_conectar = QPushButton("Conectar", objectName="principal")
        botao_conectar.clicked.connect(lambda: self.abrir_conexao())
        centro_vazio.addWidget(botao_conectar, alignment=Qt.AlignmentFlag.AlignCenter)
        centro_vazio.addStretch()

        self.abas = QTabWidget()
        for classe in ABAS:
            self.abas.addTab(classe(self), classe.titulo)
        self.pilha = QStackedWidget()
        self.pilha.addWidget(vazio)
        self.pilha.addWidget(self.abas)

        direita = QWidget()
        coluna_direita = QVBoxLayout(direita)
        coluna_direita.addWidget(self.faixa_erro)
        coluna_direita.addWidget(self.pilha, 1)
        self.botao_registro = QPushButton("Registro  ▸", checkable=True)
        self.botao_registro.toggled.connect(self._alternar_registro)
        coluna_direita.addWidget(self.botao_registro, alignment=Qt.AlignmentFlag.AlignLeft)
        self.painel_registro = QPlainTextEdit(readOnly=True, maximumBlockCount=2000)
        self.painel_registro.setFont(fonte_dados(9))
        self.painel_registro.setFixedHeight(160)
        self.painel_registro.hide()
        coluna_direita.addWidget(self.painel_registro)

        divisor = QSplitter()
        divisor.addWidget(lateral)
        divisor.addWidget(direita)
        divisor.setStretchFactor(1, 1)
        divisor.setSizes([280, 900])

        centro = QWidget()
        tudo = QVBoxLayout(centro)
        tudo.setContentsMargins(0, 0, 0, 0)
        tudo.addWidget(barra)
        tudo.addWidget(divisor, 1)
        self.setCentralWidget(centro)

    def _criar_verificador(self) -> Verificador:
        """Mesma regra da CLI, com a pergunta num diálogo."""
        if self.config.fingerprint_agente:
            return VerificadorFixo(self.config.fingerprint_agente)

        def perguntar(host: str, porta: int, fingerprint: str) -> bool:
            return self.ponte.perguntar(self._dialogo_confianca, host, porta, fingerprint)

        return AgentesConhecidos(self.config.arquivo_agentes_conhecidos, perguntar)

    def _dialogo_confianca(self, host: str, porta: int, fingerprint: str) -> bool:
        """Mostra o diálogo da impressão digital (na thread principal)."""
        return dialogos.DialogoConfianca(self, host, porta, fingerprint).exec() == 1

    # --- conexões --------------------------------------------------------

    def abrir_conexao(self, endereco: str = "") -> None:
        """Abre o diálogo de conexão e, se confirmado, conecta."""
        dialogo = dialogos.DialogoConectar(self, self.config.porta, endereco, self._segredo)
        if dialogo.exec() == 1:
            self.conectar(*dialogo.valores())

    def conectar(self, host: str, porta: int, nome: str | None, segredo: str) -> None:
        """Conecta em segundo plano; o resultado aparece na lista ou na faixa de erro."""
        self.faixa_erro.hide()
        self.statusBar().showMessage(f"Conectando a {host}:{porta}…")

        def conectado(agente: Agente) -> None:
            self._segredo = segredo
            self.statusBar().showMessage(f"Conectado a {agente.endereco}.", 5000)
            self.selecionado = agente.nome
            self.atualizar_lista()
            self._mostrar_selecionado()
            self.medir_latencia()

        def falhou(exc: Exception) -> None:
            self.statusBar().clearMessage()
            self.mostrar_erro(f"Não foi possível conectar a {host}:{porta}: {exc}")

        self.ponte.em_segundo_plano(
            lambda: self.gerenciador.conectar(host, porta, nome, segredo), conectado, falhou
        )

    def desconectar_selecionado(self) -> None:
        """Fecha a conexão do agente selecionado e o tira da lista."""
        nome = self.selecionado
        if nome is None:
            return
        self.selecionado = None

        def concluido(_=None) -> None:
            self.atualizar_lista()
            self._mostrar_selecionado()

        self.ponte.em_segundo_plano(
            lambda: self.gerenciador.desconectar(nome), concluido,
            lambda exc: (self.mostrar_erro(str(exc)), concluido()),
        )
        self._mostrar_selecionado()

    @Slot(str, str)
    def _agente_caiu(self, nome: str, motivo: str) -> None:
        """Uma conexão acabou. A saída pedida pelo operador não é avisada como erro."""
        if not any(a.nome == nome for a in self.gerenciador.agentes()):
            return
        self.mostrar_erro(f"{nome}: conexão encerrada ({motivo})")
        self.atualizar_lista()
        if nome == self.selecionado:
            self._mostrar_selecionado()

    # --- lista e seleção -------------------------------------------------

    def atualizar_lista(self) -> None:
        """Redesenha a lista: agentes conhecidos pelo gerenciador e os da configuração."""
        agentes = self.gerenciador.agentes()
        self.lista.blockSignals(True)
        self.lista.clear()
        for agente in agentes:
            ligado = agente.estado == CONECTADO
            estado = "conectado, identidade conferida" if ligado else "desconectado"
            item = QListWidgetItem(f"\u25cf  {agente.nome}\n{agente.endereco}\n{estado}")
            item.setForeground(Qt.GlobalColor.white if ligado else Qt.GlobalColor.gray)
            item.setData(Qt.ItemDataRole.AccessibleTextRole, agente.nome)
            item.setData(Qt.ItemDataRole.ToolTipRole, agente.ultimo_erro or estado)
            self.lista.addItem(item)
            if agente.nome == self.selecionado:
                self.lista.setCurrentItem(item)
        ocupados = {(a.host.lower(), a.porta) for a in agentes}
        for texto in self.config.agentes:
            host, porta = separar_endereco(texto, self.config.porta)
            if (host.lower(), porta) not in ocupados:
                item = QListWidgetItem(f"○  {host}:{porta}\nnão conectado")
                item.setForeground(Qt.GlobalColor.gray)
                item.setData(ENDERECO, f"{host}:{porta}")
                self.lista.addItem(item)
        self.lista.blockSignals(False)

    def _item_escolhido(self, item: QListWidgetItem | None, anterior=None) -> None:
        """Clique num item: seleciona o agente."""
        if item is None or item.data(ENDERECO):
            return
        self.selecionado = item.data(Qt.ItemDataRole.AccessibleTextRole)
        self._mostrar_selecionado()
        self.medir_latencia()

    def _item_ativado(self, item: QListWidgetItem) -> None:
        """Duplo clique: reconecta um agente caído ou conecta um da configuração."""
        if item.data(ENDERECO):
            self.abrir_conexao(item.data(ENDERECO))
            return
        agente = self.agente_selecionado()
        if agente is not None and agente.estado != CONECTADO:
            self.abrir_conexao(agente.endereco)

    def agente_selecionado(self) -> Agente | None:
        """O agente selecionado, ou None."""
        return next((a for a in self.gerenciador.agentes() if a.nome == self.selecionado), None)

    def _mostrar_selecionado(self) -> None:
        """Atualiza a barra superior e as abas conforme o agente selecionado."""
        agente = self.agente_selecionado()
        ligado = agente is not None and agente.estado == CONECTADO
        self.pilha.setCurrentIndex(0 if agente is None else 1)
        if agente is None:
            self.rotulo_sessao.setText("Sem sessão ativa")
        else:
            cor = DESTAQUE if ligado else ERRO
            self.rotulo_sessao.setText(
                f'<span style="color:{cor}">\u25cf</span> {agente.nome} '
                f'<span style="color:{TEXTO_FRACO}">{agente.endereco}</span>'
            )
        self.selo_tls.setVisible(ligado)
        self.botao_desconectar.setEnabled(agente is not None)
        self.rotulo_latencia.setText("")
        for indice in range(self.abas.count()):
            self.abas.widget(indice).definir_agente(agente)

    # --- avisos, registro e latência ------------------------------------

    def mostrar_erro(self, texto: str) -> None:
        """Mostra o erro numa faixa no topo, até a próxima conexão ou o próximo erro."""
        self.faixa_erro.setText(texto)
        self.faixa_erro.show()

    @Slot(str)
    def _escrever_registro(self, linha: str) -> None:
        """Acrescenta uma linha ao painel de registro."""
        self.painel_registro.appendPlainText(linha)

    def _alternar_registro(self, aberto: bool) -> None:
        """Abre ou recolhe o painel de registro."""
        self.painel_registro.setVisible(aberto)
        self.botao_registro.setText("Registro  ▾" if aberto else "Registro  ▸")

    def medir_latencia(self) -> None:
        """Mede o tempo de ida e volta de um ECHO ao agente selecionado, um por vez."""
        agente = self.agente_selecionado()
        if self._medindo or agente is None or agente.estado != CONECTADO:
            return
        self._medindo = True

        def medir() -> float:
            inicio = time.monotonic()
            agente.conn.request(Acao.ECHO, timeout=5)
            return (time.monotonic() - inicio) * 1000

        def medido(ms: float) -> None:
            self._medindo = False
            if agente.nome == self.selecionado:
                self.rotulo_latencia.setText(f"{ms:.0f} ms")

        def falhou(_: Exception) -> None:
            self._medindo = False
            self.rotulo_latencia.setText("sem resposta")

        self.ponte.em_segundo_plano(medir, medido, falhou)

    # --- encerramento ----------------------------------------------------

    def closeEvent(self, event: QCloseEvent) -> None:
        """Fecha todas as conexões e para as threads antes de a janela sumir."""
        if not self._fechada:
            self._fechada = True
            self._relogio.stop()
            self.log.removeHandler(self._registro)
            self.ponte.encerrar()
            self.gerenciador.fechar()
            self.ponte.esperar_trabalhos()
        event.accept()
