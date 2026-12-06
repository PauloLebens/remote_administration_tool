"""Conexão persistente do controlador com um agente.

Duas threads por conexão, ligadas ao resto do programa por filas:
  - leitura: recv_msg em laço -> `incoming`
  - escrita: `_outgoing` -> send_msg
Duas formas de usar, sempre casando resposta e comando pelo `id`:
  - `send()` (assíncrono): enfileira e devolve o id; a resposta chega em `incoming`.
  - `request()` (síncrono): envia e espera a resposta daquele id. A resposta vai
    direto a quem esperou, sem passar por `incoming`, então uma transferência
    de arquivo não rouba mensagens do consumidor da fila (a interface).
"""

from __future__ import annotations

import logging
import queue
import socket
import ssl
import threading
import time
from typing import Any

from controller.confianca import Verificador
from shared.auth import compute_proof
from shared.config import ControllerConfig
from shared.protocol import (
    DEFAULT_PORT, Acao, ProtocolError, Status, Tipo, make_command, make_event, validate,
)
from shared.receiver import recv_msg
from shared.sender import send_msg
from shared.tls import contexto_cliente, fingerprint_do_par

# Evento local (não vem do agente) colocado em `incoming` quando a conexão acaba.
EVENTO_DESCONECTADO = "DESCONECTADO"

# Conferência de identidade mais demorada que isto envolveu uma pessoa, e o prazo de
# autenticação do agente pode ter vencido enquanto ela comparava a impressão digital.
CONFERENCIA_DEMORADA = 1.0


class AuthError(ConnectionError):
    """O agente recusou as credenciais ou não seguiu o handshake."""


class HandshakeInterrompido(AuthError):
    """A conexão acabou no meio da autenticação, sem o agente dizer por quê."""


class AgenteOcupado(ConnectionError):
    """O agente já atende outro controlador e recusou a conexão antes do desafio."""


class Connection:
    """Sessão do controlador com um agente: conecta, autentica e mantém duas threads
    (leitura e escrita) ligadas por filas.

    Use `send()` para comandos assíncronos (a resposta chega em `incoming`) ou `request()`
    para esperar a resposta. Funciona como gerenciador de contexto: sair do `with` fecha
    a conexão.
    """
    def __init__(
        self,
        host: str,
        port: int = DEFAULT_PORT,
        *,
        secret: str,
        verificador: Verificador,
        log: logging.Logger | None = None,
        config: ControllerConfig | None = None,
    ) -> None:
        """`secret` é o segredo compartilhado do handshake. `verificador` decide se a identidade
        (impressão digital do certificado) do agente é aceita: é obrigatório, porque sem ele
        o TLS cifraria a conversa com um agente qualquer, inclusive um falso. `config` fornece os tempos limite
        padrão (conexão e requisição); sem ela valem os padrões de ControllerConfig. Só
        prepara o objeto: a rede só é usada em connect().
        """
        self._secret = secret
        self._verificador = verificador
        self.config = config or ControllerConfig()
        self.host = host
        self.port = port
        self.log = log or logging.getLogger("controlador")
        self.incoming: queue.Queue[dict[str, Any]] = queue.Queue()
        self._outgoing: queue.Queue[dict[str, Any] | None] = queue.Queue()
        self._sock: socket.socket | None = None
        self.fingerprint: str | None = None  # a identidade do agente, depois de aceita
        self._conferencia = 0.0  # segundos gastos conferindo a identidade na última tentativa
        self.endereco_local: str | None = None  # o "ip:porta" que o agente mostra na janela
        self._threads: list[threading.Thread] = []
        self._closed = threading.Event()
        self._notified = False
        self._notify_lock = threading.Lock()
        self._pending: dict[str, queue.Queue[dict[str, Any] | None]] = {}
        self._pending_lock = threading.Lock()

    @property
    def connected(self) -> bool:
        """True enquanto a conexão está aberta e nenhum dos lados a encerrou."""
        return self._sock is not None and not self._closed.is_set()

    def connect(self, timeout: float | None = None) -> None:
        """Conecta e autentica (levanta OSError, AuthError ou AgenteOcupado se falhar) e inicia
        as threads. Sem `timeout`, vale `timeout_conexao` da configuração.

        Se a conferência da identidade demorou e a autenticação caiu em seguida, tenta mais
        uma vez: a identidade já foi aceita, então a segunda tentativa não espera por ninguém.
        """
        timeout = self.config.timeout_conexao if timeout is None else timeout
        self.log.info("conectando a %s:%d", self.host, self.port)
        try:
            sock = self._abrir(timeout)
        except HandshakeInterrompido:
            if self._conferencia < CONFERENCIA_DEMORADA:
                raise
            self.log.warning("o prazo do agente venceu durante a conferência; conectando de novo")
            sock = self._abrir(timeout)
        sock.settimeout(None)
        self._sock = sock
        self._threads = [
            threading.Thread(target=self._read_loop, name="ctl-leitura", daemon=True),
            threading.Thread(target=self._write_loop, name="ctl-escrita", daemon=True),
        ]
        for t in self._threads:
            t.start()
        self.log.info("conectado a %s:%d", self.host, self.port)

    def _abrir(self, timeout: float) -> ssl.SSLSocket:
        """Uma tentativa completa: TCP, TLS, identidade e autenticação."""
        sock = socket.create_connection((self.host, self.port), timeout=timeout)
        try:
            sock = self._negociar_tls(sock)
            self._authenticate(sock)
        except BaseException:
            sock.close()
            raise
        return sock

    def _negociar_tls(self, sock: socket.socket) -> ssl.SSLSocket:
        """Cifra a conexão (TLS 1.3) e confere a identidade do agente ANTES de qualquer outra
        coisa, inclusive da autenticação por segredo.

        O contexto do cliente não valida cadeia nem nome; a garantia vem de `verificar`, que
        compara a impressão digital do certificado e levanta IdentidadeRecusada se não confiar.
        """
        try:
            cifrado = contexto_cliente().wrap_socket(sock, server_hostname=self.host)
        except ssl.SSLError as exc:
            raise ConnectionError(f"falha no handshake TLS com {self.host}:{self.port}: {exc}") from exc
        try:
            fingerprint = fingerprint_do_par(cifrado)
            inicio = time.monotonic()
            self._verificador.verificar(self.host, self.port, fingerprint)
            self._conferencia = time.monotonic() - inicio
        except BaseException:
            cifrado.close()
            raise
        self.fingerprint = fingerprint
        self.endereco_local = "{}:{}".format(*cifrado.getsockname()[:2])
        self.log.info("canal %s; identidade do agente confirmada: %s", cifrado.version(), fingerprint)
        return cifrado

    def _authenticate(self, sock: socket.socket) -> None:
        """Handshake síncrono, antes de existirem as threads (ver shared/auth.py)."""
        try:
            desafio = recv_msg(sock)
            if (
                isinstance(desafio, dict)
                and desafio.get("tipo") == Tipo.EVENTO
                and desafio.get("acao") == Acao.BYE
            ):
                motivo = (desafio.get("args") or {}).get("motivo", "sem motivo informado")
                self.log.error("conexão recusada pelo agente: %s", motivo)
                raise AgenteOcupado(f"conexão recusada pelo agente: {motivo}")
            if desafio is None:
                raise HandshakeInterrompido("o agente encerrou a conexão antes do desafio")
            if (
                desafio.get("tipo") != Tipo.EVENTO
                or desafio.get("acao") != Acao.DESAFIO
                or not isinstance((desafio.get("args") or {}).get("nonce"), str)
            ):
                raise AuthError("o agente não iniciou o handshake esperado")
            prova = compute_proof(self._secret, desafio["args"]["nonce"])
            send_msg(sock, make_command(Acao.AUTH, {"prova": prova}))
            resp = recv_msg(sock)
        except socket.timeout as exc:
            raise AuthError("tempo esgotado no handshake") from exc
        except (AuthError, AgenteOcupado):  # já dizem o motivo
            raise
        except OSError as exc:  # o agente fechou enquanto líamos ou escrevíamos
            raise HandshakeInterrompido(f"conexão perdida no handshake: {exc}") from exc
        if resp is None:
            self.log.error("autenticação interrompida: conexão encerrada pelo agente")
            raise HandshakeInterrompido("autenticação recusada: conexão encerrada pelo agente")
        if resp.get("status") != Status.OK:
            motivo = resp.get("erro", "motivo não informado")
            self.log.error("autenticação recusada: %s", motivo)
            raise AuthError(f"autenticação recusada: {motivo}")
        self.log.info("autenticado em %s:%d", self.host, self.port)

    def send(self, acao: str, args: dict[str, Any] | None = None) -> str:
        """Enfileira um comando e devolve seu id (a resposta virá com o mesmo id)."""
        if not self.connected:
            raise ConnectionError("não conectado")
        cmd = make_command(acao, args)
        self._outgoing.put(cmd)
        return cmd["id"]

    def request(
        self, acao: str, args: dict[str, Any] | None = None, timeout: float | None = None
    ) -> dict[str, Any]:
        """Envia um comando e espera a resposta com o mesmo id.

        Sem `timeout`, vale `timeout_requisicao` da configuração. Levanta TimeoutError se
        o agente não responder a tempo e ConnectionError se a conexão cair. Não chame da thread de leitura (ela é quem entrega).
        """
        timeout = self.config.timeout_requisicao if timeout is None else timeout
        cmd = make_command(acao, args)
        espera: queue.Queue[dict[str, Any] | None] = queue.Queue(maxsize=1)
        with self._pending_lock:
            if not self.connected:
                raise ConnectionError("não conectado")
            self._pending[cmd["id"]] = espera
        self._outgoing.put(cmd)
        try:
            resp = espera.get(timeout=timeout)
        except queue.Empty:
            raise TimeoutError(f"sem resposta a {acao} em {timeout:g}s") from None
        finally:
            with self._pending_lock:
                self._pending.pop(cmd["id"], None)
        if resp is None:
            raise ConnectionError("conexão encerrada antes da resposta")
        return resp

    def _fail_pending(self) -> None:
        """Acorda quem espera resposta quando a conexão acaba."""
        with self._pending_lock:
            for espera in self._pending.values():
                try:
                    espera.put_nowait(None)
                except queue.Full:
                    pass

    def close(self) -> None:
        """Encerra a conexão. Pode ser chamado mais de uma vez: acorda quem espera resposta, para
        as threads e avisa a desconexão uma única vez.
        """
        if self._closed.is_set():
            self._close_socket()  # a queda pode ter vindo do agente: garante o fechamento
            return
        self._closed.set()
        self._outgoing.put(None)  # acorda a thread de escrita
        self._close_socket()
        self._fail_pending()
        for t in self._threads:
            if t is not threading.current_thread():
                t.join(timeout=2)
        self._notify_disconnect("encerrada localmente")

    def _close_socket(self) -> None:
        """Fecha o socket ignorando erros: ele pode já ter sido fechado pelo outro lado ou por
        outra thread.
        """
        if self._sock is None:
            return
        for op in (lambda: self._sock.shutdown(socket.SHUT_RDWR), self._sock.close):
            try:
                op()
            except OSError:
                pass

    def __enter__(self) -> "Connection":
        """Permite `with Connection(...) as conn`."""
        return self

    def __exit__(self, *exc) -> None:
        """Fecha a conexão ao sair do `with`, mesmo se houve exceção."""
        self.close()

    # --- threads ---------------------------------------------------------

    def _read_loop(self) -> None:
        """Thread de leitura: entrega cada resposta a quem espera por ela (request) e o resto à
        fila `incoming`. Ao terminar, por qualquer motivo, fecha tudo e avisa a desconexão.
        """
        reason = "agente encerrou a conexão"
        try:
            while True:
                msg = recv_msg(self._sock)
                if msg is None:  # fim limpo: foi o agente, ou fomos nós em close()?
                    if self._closed.is_set():
                        reason = "encerrada localmente"
                    break
                validate(msg)
                self.log.info("recebido %s de %s:%d (id=%s)", msg["acao"], self.host, self.port, msg["id"])
                if msg["tipo"] == Tipo.RESPOSTA:
                    with self._pending_lock:
                        espera = self._pending.get(msg["id"])
                    if espera is not None:  # alguém está esperando por esta resposta
                        espera.put(msg)
                        continue
                self.incoming.put(msg)
        except (ProtocolError, ConnectionError, OSError) as exc:
            reason = "encerrada localmente" if self._closed.is_set() else f"erro: {exc}"
        finally:
            self._closed.set()
            self._outgoing.put(None)
            self._close_socket()
            self._fail_pending()
            self._notify_disconnect(reason)

    def _write_loop(self) -> None:
        """Thread de escrita: envia os comandos da fila, um por vez e na ordem. Um `None` na fila
        é o sinal para parar.
        """
        while True:
            cmd = self._outgoing.get()
            if cmd is None:
                break
            try:
                send_msg(self._sock, cmd)
                self.log.info("enviado %s a %s:%d (id=%s)", cmd["acao"], self.host, self.port, cmd["id"])
            except (OSError, ProtocolError) as exc:
                self.log.error("falha ao enviar %s a %s:%d: %s", cmd["acao"], self.host, self.port, exc)
                break

    def _notify_disconnect(self, motivo: str) -> None:
        """Coloca o evento DESCONECTADO em `incoming`, uma única vez, para a interface saber que
        a conexão acabou e por quê.
        """
        with self._notify_lock:  # avisa uma única vez
            if self._notified:
                return
            self._notified = True
        self.log.info("desconectado de %s:%d: %s", self.host, self.port, motivo)
        self.incoming.put(make_event(EVENTO_DESCONECTADO, {"motivo": motivo}))
