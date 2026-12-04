"""Ponte entre a rede e a interface: nenhuma chamada de rede roda na thread da janela.

O trabalho lento (conectar, pedir, transferir) vai para um grupo de threads. O resultado
volta por um sinal do Qt em modo enfileirado, então quem mexe nos widgets é sempre a thread
principal. Os eventos das conexões são lidos por uma thread e viram sinais do mesmo jeito.
"""

from __future__ import annotations

import concurrent.futures
import queue
import threading
from typing import Any, Callable

from PySide6.QtCore import QObject, Qt, QThread, QThreadPool, Signal, Slot

from controller.connection import EVENTO_DESCONECTADO
from controller.gerenciador import Gerenciador

TRABALHOS_SIMULTANEOS = 16  # um EXEC demorado ocupa uma thread até responder

Pergunta = Callable[[str, int, str], bool]


class Ponte(QObject):
    """Leva trabalho para fora da thread da interface e traz os resultados de volta.

    Deve ser criada na thread principal.
    """

    evento_recebido = Signal(str, object)  # nome do agente, mensagem
    agente_desconectou = Signal(str, str)  # nome do agente, motivo
    registro = Signal(str)  # uma linha do log do controlador
    _chamada = Signal(object)

    def __init__(self, pai: QObject | None = None) -> None:
        """Prepara o grupo de threads; os eventos só são lidos depois de `ouvir`."""
        super().__init__(pai)
        self._chamada.connect(self._chamar, Qt.ConnectionType.QueuedConnection)
        self._grupo = QThreadPool(self)
        self._grupo.setMaxThreadCount(TRABALHOS_SIMULTANEOS)
        self._encerrada = threading.Event()
        self._lock = threading.Lock()  # região crítica: `_perguntas`
        self._perguntas: set[concurrent.futures.Future] = set()
        self._ouvinte: threading.Thread | None = None

    # --- trabalho em segundo plano --------------------------------------

    def em_segundo_plano(
        self,
        trabalho: Callable[[], Any],
        ao_concluir: Callable[[Any], None] | None = None,
        ao_falhar: Callable[[Exception], None] | None = None,
    ) -> None:
        """Roda `trabalho` fora da thread da interface; depois chama, nela, `ao_concluir`
        com o resultado ou `ao_falhar` com a exceção.
        """

        def rodar() -> None:
            try:
                valor = trabalho()
            except Exception as exc:
                self.na_interface(ao_falhar, exc)
            else:
                self.na_interface(ao_concluir, valor)

        self._grupo.start(rodar)

    def na_interface(self, funcao: Callable[..., None] | None, *args: Any) -> None:
        """Pede que `funcao(*args)` rode na thread principal. Pode ser chamada de qualquer thread."""
        if funcao is not None and not self._encerrada.is_set():
            self._chamada.emit((funcao, args))

    @Slot(object)
    def _chamar(self, pedido: tuple[Callable[..., None], tuple]) -> None:
        """Executa, na thread principal, o que as outras threads pediram."""
        funcao, args = pedido
        if not self._encerrada.is_set():
            funcao(*args)

    # --- pergunta que precisa da janela ---------------------------------

    def perguntar(self, dialogo: Pergunta, host: str, porta: int, fingerprint: str) -> bool:
        """Mostra `dialogo` na thread principal e espera a resposta do operador.

        É o que a confirmação da impressão digital usa: ela é pedida pela thread que está
        conectando. Se a interface fechar antes, a resposta é "não".
        """
        if QThread.currentThread() is self.thread():
            return dialogo(host, porta, fingerprint)
        resposta: concurrent.futures.Future = concurrent.futures.Future()
        with self._lock:
            if self._encerrada.is_set():
                return False
            self._perguntas.add(resposta)

        def mostrar() -> None:
            try:
                confirmado = dialogo(host, porta, fingerprint)
            except Exception:
                confirmado = False
            if not resposta.done():
                resposta.set_result(confirmado)

        self.na_interface(mostrar)
        try:
            return resposta.result()
        finally:
            with self._lock:
                self._perguntas.discard(resposta)

    # --- eventos das conexões -------------------------------------------

    def ouvir(self, gerenciador: Gerenciador) -> None:
        """Começa a transformar em sinais o que chega em `gerenciador.eventos`."""

        def ler() -> None:
            while not self._encerrada.is_set():
                try:
                    nome, msg = gerenciador.eventos.get(timeout=0.2)
                except queue.Empty:
                    continue
                if msg["acao"] == EVENTO_DESCONECTADO:
                    motivo = (msg.get("args") or {}).get("motivo", "")
                    self.na_interface(self.agente_desconectou.emit, nome, motivo)
                else:
                    self.na_interface(self.evento_recebido.emit, nome, msg)

        self._ouvinte = threading.Thread(target=ler, name="interface-eventos", daemon=True)
        self._ouvinte.start()

    def encerrar(self) -> None:
        """Para de entregar resultados e responde "não" às perguntas pendentes."""
        with self._lock:
            self._encerrada.set()
            for resposta in self._perguntas:
                if not resposta.done():
                    resposta.set_result(False)
        if self._ouvinte is not None:
            self._ouvinte.join(1)

    def esperar_trabalhos(self, prazo_ms: int = 3000) -> bool:
        """Espera as threads de trabalho terminarem (depois de fechar as conexões)."""
        return self._grupo.waitForDone(prazo_ms)
