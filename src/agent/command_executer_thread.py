"""Filas de trabalho da sessão: threads que executam comandos enquanto a leitura continua.

É o produtor-consumidor clássico. A thread de leitura da Session (produtora) coloca tarefas
numa fila limitada e um grupo de threads (consumidoras) as executa. A fila é a região
crítica compartilhada: o queue.Queue já a protege com um lock e variáveis de condição.

A fila é limitada de propósito (contrapressão): quando enche, o pedido é recusado na hora,
em vez de a memória do agente crescer sem limite.

São threads próprias do tipo daemon, e não um ThreadPoolExecutor, porque o Python espera as
threads do executor terminarem antes de sair: um comando preso seguraria o programa depois
do kill switch.
"""

from __future__ import annotations

import logging
import queue
import threading
import time
from typing import Callable

Tarefa = Callable[[], None]


class FilaDeTrabalho:
    """Fila limitada de tarefas, consumida por um número fixo de threads.

    Com uma só thread, as tarefas rodam na ordem em que entraram (é o caso do mouse e do
    teclado). Com várias, uma tarefa lenta não segura as demais.
    """

    def __init__(self, nome: str, workers: int, capacidade: int, log: logging.Logger) -> None:
        """`nome` identifica as threads; `workers` é quantas consomem a fila; `capacidade`,
        quantas tarefas podem esperar a vez (as que já estão rodando não contam).
        """
        self.log = log
        self._fila: queue.Queue[Tarefa | None] = queue.Queue(maxsize=capacidade)
        self._parando = threading.Event()
        self._threads = [
            threading.Thread(target=self._consumir, name=f"{nome}-{n}", daemon=True)
            for n in range(1, workers + 1)
        ]

    def iniciar(self) -> None:
        """Liga as threads consumidoras."""
        for thread in self._threads:
            thread.start()

    def enfileirar(self, tarefa: Tarefa) -> bool:
        """Coloca a tarefa na fila sem esperar. False se a fila está cheia ou parando."""
        if self._parando.is_set():
            return False
        try:
            self._fila.put_nowait(tarefa)
        except queue.Full:
            return False
        return True

    def parar(self, prazo: float) -> bool:
        """Descarta o que não começou, pede às threads que saiam e espera até `prazo` segundos.

        Devolve False se alguma ainda estiver presa numa tarefa; por ser daemon, ela não
        impede o programa de terminar.
        """
        self._parando.set()
        fim = time.monotonic() + prazo
        while True:  # descarta as pendentes
            try:
                self._fila.get_nowait()
            except queue.Empty:
                break
        try:
            for _ in self._threads:  # um sentinela None por thread
                self._fila.put(None, timeout=max(0.0, fim - time.monotonic()))
        except queue.Full:
            pass
        for thread in self._threads:
            if thread.ident is not None:
                thread.join(max(0.0, fim - time.monotonic()))
        return not any(thread.is_alive() for thread in self._threads)

    def _consumir(self) -> None:
        """Laço de cada thread: pega a próxima tarefa e a executa, até o sentinela None.

        Uma tarefa que falha é registrada no log e não derruba a thread.
        """
        while (tarefa := self._fila.get()) is not None:
            if not self._parando.is_set():
                try:
                    tarefa()
                except Exception:
                    self.log.exception("falha inesperada numa tarefa da sessão")
            if self._parando.is_set() and self._fila.empty():
                break
