"""Vários agentes ao mesmo tempo (RF12): um controlador, várias conexões.

Cada Connection tem as próprias threads de leitura e escrita. Aqui há ainda uma thread por
conexão, que repassa o que chega em `incoming` para uma fila única (`Gerenciador.eventos`),
com o nome do agente. Assim quem mostra os eventos consome uma fila só, e a queda de um
agente não afeta os outros.

Este módulo não usa terminal nem Qt: é o modelo que a CLI e a interface gráfica exibem. Cada
agente continua atendendo um controlador por vez.
"""

from __future__ import annotations

import logging
import queue
import threading
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Any, Callable

from controller.confianca import Verificador
from controller.connection import EVENTO_DESCONECTADO, Connection
from shared.config import ControllerConfig
from shared.protocol import Acao, ProtocolError, make_command, make_response

CONECTADO = "conectado"
DESCONECTADO = "desconectado"


@dataclass
class Agente:
    """Um agente conhecido pelo controlador e a situação da conexão com ele."""

    nome: str
    host: str
    porta: int
    conn: Connection
    estado: str = CONECTADO
    ultimo_erro: str | None = None
    conectado_em: datetime | None = None

    @property
    def endereco(self) -> str:
        """`host:porta`, como o operador digita."""
        return f"{self.host}:{self.porta}"


class _VerificadorEmFila:
    """Atende uma verificação de identidade por vez.

    Duas conexões simultâneas gravariam o arquivo de agentes conhecidos ao mesmo tempo, e o
    operador receberia duas perguntas misturadas (região crítica).
    """

    def __init__(self, verificador: Verificador) -> None:
        """`verificador` é quem decide de verdade."""
        self._verificador = verificador
        self._lock = threading.Lock()

    def verificar(self, host: str, porta: int, fingerprint: str) -> None:
        """Repassa a verificação, uma de cada vez."""
        with self._lock:
            self._verificador.verificar(host, porta, fingerprint)


class Gerenciador:
    """Mantém as conexões com vários agentes. Os métodos podem ser chamados de várias threads.

    `eventos` recebe tuplas (nome do agente, mensagem) de todas as conexões, inclusive o
    evento de desconexão.
    """

    def __init__(
        self,
        *,
        verificador: Verificador,
        secret: str | None = None,
        config: ControllerConfig | None = None,
        log: logging.Logger | None = None,
    ) -> None:
        """`secret` é o segredo compartilhado do laboratório (pode faltar se cada `conectar`
        informar o seu) e `verificador` decide em que identidade confiar (por `host:porta`).
        Nenhuma conexão é aberta aqui.
        """
        self._secret = secret
        self._verificador = _VerificadorEmFila(verificador)
        self.config = config or ControllerConfig()
        self.log = log or logging.getLogger("controlador")
        self.eventos: queue.Queue[tuple[str, dict[str, Any]]] = queue.Queue()
        self._lock = threading.Lock()  # região crítica: os quatro atributos abaixo
        self._agentes: dict[str, Agente] = {}
        self._conectando: set[tuple[str, int]] = set()
        self._repasses: list[threading.Thread] = []
        self._fechado = False

    # --- conexões --------------------------------------------------------

    def conectar(
        self,
        host: str,
        porta: int | None = None,
        nome: str | None = None,
        segredo: str | None = None,
    ) -> Agente:
        """Conecta e autentica um agente (sem `porta`, vale a da configuração).

        Sem `nome`, usa o hostname informado pelo agente; nome repetido ganha `-2`, `-3`.
        `segredo` substitui o do construtor. Levanta ValueError se já houver conexão com
        esse endereço ou faltar o segredo, e as exceções de Connection.connect (todas
        subclasses de OSError) se a conexão falhar.
        """
        porta = self.config.porta if porta is None else porta
        segredo = segredo or self._secret
        if not segredo:
            raise ValueError("informe o segredo compartilhado")
        if nome is not None and (not nome or any(c.isspace() for c in nome)):
            raise ValueError("o nome do agente não pode ser vazio nem ter espaços")
        chave = (host.lower(), porta)
        with self._lock:
            if self._fechado:
                raise ValueError("o gerenciador foi fechado")
            if chave in self._conectando or any(
                a.estado == CONECTADO and (a.host.lower(), a.porta) == chave
                for a in self._agentes.values()
            ):
                raise ValueError(f"já há uma conexão com {host}:{porta}")
            self._conectando.add(chave)
        try:
            conn = Connection(
                host, porta, secret=segredo, verificador=self._verificador,
                log=self.log, config=self.config,
            )
            try:
                conn.connect()
            except ProtocolError as exc:
                raise ConnectionError(f"resposta inválida de {host}:{porta}: {exc}") from exc
            padrao = nome or self._hostname(conn) or f"{host}:{porta}"
            return self._registrar(chave, nome, padrao, Agente(
                padrao, host, porta, conn, conectado_em=datetime.now(timezone.utc),
            ))
        finally:
            with self._lock:
                self._conectando.discard(chave)

    def _hostname(self, conn: Connection) -> str | None:
        """O hostname informado pelo SYSINFO, sem espaços, ou None se não der para obter."""
        try:
            nome = conn.request(Acao.SYSINFO)["resultado"]["hostname"]
            return "-".join(str(nome).split()) or None
        except (OSError, KeyError, TypeError):
            return None

    def _registrar(
        self, chave: tuple[str, int], pedido: str | None, padrao: str, agente: Agente
    ) -> Agente:
        """Coloca o agente recém-conectado na lista, com um nome livre, e liga o repasse.

        Uma entrada antiga desconectada do mesmo endereço é substituída, mantendo o nome.
        """
        with self._lock:
            if self._fechado:
                agente.conn.close()
                raise ValueError("o gerenciador foi fechado")
            for antigo in list(self._agentes.values()):
                if (antigo.host.lower(), antigo.porta) == chave:
                    del self._agentes[antigo.nome]
                    padrao = pedido or antigo.nome
            nome, n = padrao, 1
            while nome in self._agentes:
                n += 1
                nome = f"{padrao}-{n}"
            agente.nome = nome
            self._agentes[nome] = agente
            repasse = threading.Thread(
                target=self._repassar, args=(agente,), name=f"ger-{nome}", daemon=True
            )
            self._repasses.append(repasse)
            repasse.start()
            return replace(agente)

    def _repassar(self, agente: Agente) -> None:
        """Thread de um agente: leva o que chega em `incoming` para `eventos` até a conexão
        acabar, quando marca o agente como desconectado.
        """
        while True:
            msg = agente.conn.incoming.get()
            acabou = msg.get("acao") == EVENTO_DESCONECTADO
            if acabou:
                with self._lock:
                    agente.estado = DESCONECTADO
                    agente.ultimo_erro = (msg.get("args") or {}).get("motivo")
            self.eventos.put((agente.nome, msg))
            if acabou:
                return

    def desconectar(self, nome: str) -> None:
        """Fecha a conexão com o agente e o tira da lista."""
        with self._lock:
            agente = self._agentes.pop(nome, None)
        if agente is None:
            raise ValueError(self._desconhecido(nome))
        agente.conn.close()

    def fechar(self) -> None:
        """Desconecta todos. Depois disso não se conecta mais ninguém."""
        with self._lock:
            self._fechado = True
            agentes = list(self._agentes.values())
            repasses = list(self._repasses)
        for agente in agentes:
            agente.conn.close()
        for repasse in repasses:
            repasse.join(2)

    # --- consulta --------------------------------------------------------

    def agentes(self) -> list[Agente]:
        """Cópias dos agentes, na ordem em que entraram: quem recebe pode ler sem lock."""
        with self._lock:
            return [replace(a) for a in self._agentes.values()]

    def obter(self, nome: str) -> Agente:
        """Cópia do agente `nome`. ValueError se não existir."""
        with self._lock:
            agente = self._agentes.get(nome)
            if agente is not None:
                return replace(agente)
        raise ValueError(self._desconhecido(nome))

    def _desconhecido(self, nome: str) -> str:
        """Mensagem para um nome que não está na lista."""
        nomes = ", ".join(a.nome for a in self.agentes()) or "nenhum"
        return f"não há agente chamado '{nome}' (agentes: {nomes})"

    # --- pedidos a todos -------------------------------------------------

    def em_todos(
        self,
        acao: str,
        args: dict[str, Any] | None = None,
        timeout: float | None = None,
        ao_responder: Callable[[str, dict[str, Any]], None] | None = None,
    ) -> dict[str, dict[str, Any]]:
        """Envia o mesmo comando a todos os agentes conectados, em paralelo.

        Devolve {nome: resposta}; falha de rede ou prazo estourado vira uma resposta de erro
        para aquele agente. `ao_responder(nome, resposta)` é chamada assim que cada um
        responde, uma de cada vez, sem esperar os mais lentos.
        """
        if timeout is None and acao == Acao.EXEC:
            timeout = self.config.timeout_exec
        alvos = [a for a in self.agentes() if a.estado == CONECTADO]
        respostas: dict[str, dict[str, Any]] = {}
        lock = threading.Lock()  # região crítica: `respostas` e a chamada de ao_responder

        def pedir(agente: Agente) -> None:
            try:
                resposta = agente.conn.request(acao, args, timeout=timeout)
            except (OSError, ProtocolError) as exc:  # TimeoutError é um OSError
                resposta = make_response(make_command(acao, args), erro=f"{type(exc).__name__}: {exc}")
            with lock:
                respostas[agente.nome] = resposta
                if ao_responder is not None:
                    ao_responder(agente.nome, resposta)

        threads = [threading.Thread(target=pedir, args=(a,), daemon=True) for a in alvos]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        return {a.nome: respostas[a.nome] for a in alvos if a.nome in respostas}
