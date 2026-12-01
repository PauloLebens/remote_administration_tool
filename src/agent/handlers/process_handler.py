"""PS e KILL (RF11): listar os processos do agente e encerrar um deles pelo PID.

Protocolo
---------
  PS   {filtro?, limite?}
      -> {processos: [{pid, ppid, nome, usuario, cpu_percentual, memoria_rss, estado,
                       criado_em}], total, truncado, pid_agente}
  KILL {pid, forcar?}
      -> {pid, nome, encerrado, forcado}

O KILL recusa o próprio agente, os ancestrais dele e os processos de sistema 0, 1 e 4.
Encerrar o agente pela rede contornaria o kill switch local, que é quem tem esse papel. A
recusa evita acidentes e não é uma barreira de segurança: quem pode usar o EXEC consegue
encerrar processos por um comando de shell, porque o agente não é um sandbox.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable

import psutil

from agent.handlers.args import booleano, inteiro
from shared.protocol import Acao

log = logging.getLogger("agente.processos")

LIMITE_PADRAO = 1000
LIMITE_MAX = 5000
PID_MAX = 2**31 - 1
INTERVALO_CPU = 0.2  # segundos entre as duas amostras de uso de CPU
ESPERA_ENCERRAR = 3.0  # quanto o KILL espera o processo terminar
PIDS_DO_SISTEMA = frozenset({0, 1, 4})  # ocioso, init/launchd e System (Windows)


def _ler(consulta: Callable[[], Any]) -> Any:
    """Um atributo do processo, ou None se o sistema negar o acesso ou ele for um zumbi.

    Processo que deixou de existir continua levantando NoSuchProcess, para quem chama
    descartá-lo. A ordem importa: no psutil, ZombieProcess é um tipo de NoSuchProcess.
    """
    try:
        return consulta()
    except (psutil.AccessDenied, psutil.ZombieProcess):
        return None


def _pais() -> dict[int, int] | None:
    """No Windows, o PID do pai de todos os processos, lido de uma vez; nos outros, None.

    Lá, cada chamada a Process.ppid() relê a lista inteira de processos: com centenas deles,
    o PS passava do prazo do controlador. A função usada é interna do psutil; se uma versão
    futura a remover, volta-se à consulta de um processo por vez.
    """
    if os.name != "nt":
        return None
    mapa = getattr(psutil._psplatform, "ppid_map", None)
    return None if mapa is None else mapa()


def _descrever(processo: psutil.Process, pais: dict[int, int] | None = None) -> dict[str, Any]:
    """Os campos de um processo no formato do protocolo.

    `estado` vem como null no Windows: ele só distingue "em execução" de "suspenso", e cada
    consulta percorre todos os processos do sistema, o que também atrasava muito o PS.
    """
    with processo.oneshot():  # lê tudo de uma vez: menos chamadas de sistema
        memoria = _ler(processo.memory_info)
        criado = _ler(processo.create_time)
        return {
            "pid": processo.pid,
            "ppid": _ler(processo.ppid) if pais is None else pais.get(processo.pid),
            "nome": _ler(processo.name),
            "usuario": _ler(processo.username),
            "cpu_percentual": _ler(lambda: processo.cpu_percent(None)),
            "memoria_rss": None if memoria is None else memoria.rss,
            "estado": None if os.name == "nt" else _ler(processo.status),
            "criado_em": None if criado is None
            else datetime.fromtimestamp(criado, timezone.utc).isoformat(),
        }


def _combina(processo: dict[str, Any], termo: str) -> bool:
    """True se `termo` aparece no nome ou no usuário, sem diferenciar maiúsculas."""
    return any(termo in (processo[campo] or "").casefold() for campo in ("nome", "usuario"))


class ProcessHandlers:
    """Tratadores de PS e KILL (RF11)."""

    def __init__(self, intervalo_cpu: float = INTERVALO_CPU, espera: float = ESPERA_ENCERRAR) -> None:
        """`intervalo_cpu` é o tempo entre as amostras de CPU do PS; `espera`, quanto o KILL
        aguarda o processo terminar. Existem como parâmetros para os testes não demorarem.
        """
        self.intervalo_cpu = intervalo_cpu
        self.espera = espera
        # O psutil reaproveita os mesmos objetos Process entre listagens, e a amostra de CPU
        # fica neles: dois PS simultâneos estragariam a medida um do outro (região crítica).
        self._lock_ps = threading.Lock()

    def registrar(self, handlers: dict[str, Any]) -> None:
        """Registra PS e KILL no dicionário de tratadores do servidor."""
        handlers[Acao.PS] = self.ps
        handlers[Acao.KILL] = self.kill

    # --- PS --------------------------------------------------------------

    def _amostrar(self) -> list[psutil.Process]:
        """Processos atuais, já com a primeira amostra de CPU feita.

        O uso de CPU é uma taxa: o psutil só a calcula entre duas leituras. A primeira serve
        de referência, esperamos `intervalo_cpu` e a segunda (em _descrever) dá o resultado.
        O valor é por núcleo, então um processo com várias threads pode passar de 100%.
        """
        processos = list(psutil.process_iter())
        if os.name == "nt":
            # PID 0 no Windows é o tempo ocioso: viria sempre no topo, com centenas de %.
            processos = [p for p in processos if p.pid != 0]
        for processo in processos:
            try:
                processo.cpu_percent(None)
            except psutil.Error:  # sumiu ou negou acesso: tratado na segunda leitura
                pass
        time.sleep(self.intervalo_cpu)
        return processos

    def ps(self, msg: dict[str, Any]) -> dict[str, Any]:
        """PS (RF11): lista os processos, do que mais usa CPU para o que menos usa.

        `filtro` busca no nome e no usuário; `limite` corta a lista (marcando `truncado`), e
        `total` conta tudo que passou pelo filtro. Um processo que termina durante a listagem
        é ignorado; um campo sem permissão de leitura vem como null.
        """
        args = msg.get("args") or {}
        filtro = args.get("filtro", "")
        if not isinstance(filtro, str):
            raise ValueError(f"'filtro' deve ser um texto (recebido: {filtro!r})")
        limite = inteiro(args, "limite", LIMITE_PADRAO, minimo=1, maximo=LIMITE_MAX)

        encontrados = []
        with self._lock_ps:
            processos = self._amostrar()
            pais = _pais()
            for processo in processos:
                try:
                    descricao = _descrever(processo, pais)
                except psutil.NoSuchProcess:
                    continue
                if _combina(descricao, filtro.casefold()):
                    encontrados.append(descricao)
        encontrados.sort(key=lambda p: (-(p["cpu_percentual"] or 0.0), p["pid"]))
        return {
            "processos": encontrados[:limite],
            "total": len(encontrados),
            "truncado": len(encontrados) > limite,
            "pid_agente": os.getpid(),
        }

    # --- KILL ------------------------------------------------------------

    @staticmethod
    def _pids_do_agente() -> set[int]:
        """O PID do agente e os de todos os ancestrais (o terminal que o iniciou, etc.)."""
        agente = psutil.Process()
        return {agente.pid, *(p.pid for p in agente.parents())}

    def kill(self, msg: dict[str, Any]) -> dict[str, Any]:
        """KILL (RF11): encerra o processo `pid` e diz se ele realmente terminou.

        Sem `forcar` pede o encerramento (SIGTERM no POSIX) e espera; se o processo não sair
        no prazo, devolve `encerrado: false`. Com `forcar` mata na hora (SIGKILL). No Windows
        não há pedido gentil: as duas formas usam TerminateProcess.
        """
        args = msg.get("args") or {}
        pid = inteiro(args, "pid", minimo=1, maximo=PID_MAX)
        forcar = booleano(args, "forcar", False)
        if pid in PIDS_DO_SISTEMA:
            raise ValueError(f"o PID {pid} é um processo do sistema e não pode ser encerrado")
        try:
            if pid in self._pids_do_agente():
                raise ValueError(
                    f"o PID {pid} é o próprio agente ou quem o iniciou; "
                    "para encerrá-lo use o kill switch na máquina do agente"
                )
            processo = psutil.Process(pid)
            nome = _ler(processo.name) or "?"
        except psutil.NoSuchProcess:
            raise ValueError(f"não existe processo com o PID {pid}") from None
        except psutil.AccessDenied:
            raise ValueError(f"sem permissão para consultar o PID {pid}") from None

        try:
            if forcar:
                processo.kill()
            else:
                processo.terminate()
            processo.wait(timeout=self.espera)
            encerrado = True
        except psutil.TimeoutExpired:
            encerrado = False
        except psutil.NoSuchProcess:  # terminou sozinho entre a consulta e o sinal
            encerrado = True
        except psutil.AccessDenied:
            raise ValueError(f"sem permissão para encerrar o PID {pid}") from None

        # %r no nome: ele vem do sistema e não pode quebrar a linha do log
        log.info("KILL: PID %d (%r) forcar=%s encerrado=%s", pid, nome, forcar, encerrado)
        return {"pid": pid, "nome": nome, "encerrado": encerrado, "forcado": forcar}
