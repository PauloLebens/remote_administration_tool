"""Servidor TCP do agente: escuta, atende um controlador por vez e recusa os demais."""

from __future__ import annotations

import logging
import socket
import ssl
import threading
import time

from agent.handlers.exec_handler import ExecHandler
from agent.handlers.files_handler import FileHandlers
from agent.handlers.input_handler import InputHandlers
from agent.handlers.process_handler import ProcessHandlers
from agent.handlers.screen_handler import ScreenHandlers
from agent.handlers.sysinfo_handler import handle_sysinfo
from agent.session import Handler, Observador, Session
from agent.so.captura import CapturaBackend
from agent.so.entrada import InputBackend
from shared.config import AgentConfig
from shared.protocol import Acao, make_event
from shared.sender import send_msg

MOTIVO_OCUPADO = "ocupado: o agente já atende outro controlador"
ESPERA_PELA_VAGA = 2.0  # a sessão anterior pode estar terminando quando a nova chega
CONEXOES_PENDENTES_MAX = 8  # conexões ainda sem vaga; limita as threads que um estranho cria
PRAZO_DE_ENCERRAMENTO = 2.5  # quanto serve_forever espera as conexões depois do stop()


def default_handlers(
    config: AgentConfig,
    entrada: InputBackend | None = None,
    captura: CapturaBackend | None = None,
) -> dict[str, Handler]:
    """Tratadores disponíveis, já com os limites da configuração. Cada etapa nova registra
    suas ações aqui.

    Mouse e teclado só são registrados se houver um `entrada` (backend de injeção), e a
    captura de tela só se houver uma `captura`.
    """
    handlers: dict[str, Handler] = {
        Acao.ECHO: lambda msg: {"eco": msg.get("args", {})},
        Acao.EXEC: ExecHandler.de_config(config).handle,
        Acao.SYSINFO: handle_sysinfo,
    }
    FileHandlers.de_config(config).registrar(handlers)
    ProcessHandlers().registrar(handlers)
    if entrada is not None:
        InputHandlers(entrada).registrar(handlers)
    if captura is not None:
        ScreenHandlers(captura).registrar(handlers)
    return handlers


class AgentServer:
    """Servidor TCP do agente: escuta numa porta e atende um controlador por vez (Session).

    A thread de serve_forever só aceita conexões. Cada conexão ganha a própria thread, que
    faz o TLS e disputa a única vaga de sessão: quem não a consegue recebe a recusa. Assim um
    segundo controlador não fica pendurado sem resposta.

    Uso: open() abre a porta, serve_forever() atende e stop() encerra, de qualquer thread,
    derrubando também a sessão ativa. É a base do kill switch.
    """
    def __init__(
        self,
        config: AgentConfig,
        *,
        secret: str,
        contexto_tls: ssl.SSLContext,
        handlers: dict[str, Handler] | None = None,
        log: logging.Logger | None = None,
        observador: Observador | None = None,
        entrada: InputBackend | None = None,
        captura: CapturaBackend | None = None,
    ) -> None:
        """`secret` é obrigatório: sem autenticação o agente não sobe, e ele não faz parte da
        configuração (nunca fica em arquivo). `contexto_tls` também é obrigatório: o canal é
        sempre cifrado, não existe modo de texto claro (ver shared/tls.py). `handlers` substitui o conjunto padrão de
        ações. Com `config.porta == 0` o SO escolhe a porta (útil em testes).

        `observador` é o indicador visível. `entrada` é o backend de mouse e teclado, e só
        vale junto com o `observador`: a entrada remota existe somente dentro de uma sessão
        visível (Seção 3). Sem indicador, MOUSE_* e KEY nem são registrados. O mesmo vale para
        `captura`, o backend de captura de tela: SCREENSHOT só existe com o indicador visível.
        """
        if not secret:  # sem autenticação o agente não sobe
            raise ValueError("o agente exige um segredo compartilhado")
        self._secret = secret
        self._contexto_tls = contexto_tls
        self.config = config
        self.auth_timeout = config.auth_timeout
        self.host = config.host
        self.port = config.porta
        self.observador = observador
        self.handlers = (
            handlers if handlers is not None
            else default_handlers(
                config,
                entrada if observador is not None else None,
                captura if observador is not None else None,
            )
        )
        self.log = log or logging.getLogger("agente")
        self._listener: socket.socket | None = None
        self._stop = threading.Event()
        self._vaga = threading.Lock()  # quem a detém é a única sessão
        self._pendentes = threading.BoundedSemaphore(CONEXOES_PENDENTES_MAX)
        self._lock = threading.Lock()  # região crítica: _session e _conexoes
        self._session: Session | None = None
        self._conexoes: dict[threading.Thread, socket.socket] = {}

    def open(self) -> None:
        """Abre a porta. Separado de serve_forever para que quem chama saiba
        a porta real (útil com port=0 nos testes) antes de começar a aceitar."""
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            # Windows: SO_REUSEADDR deixaria dois agentes dividirem a mesma porta, sem aviso
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((self.host, self.port))
        except OSError:  # porta em uso: não deixa o socket aberto para trás
            sock.close()
            raise
        sock.listen(CONEXOES_PENDENTES_MAX)
        sock.settimeout(0.5)  # o accept acorda a cada 0,5 s para checar stop()
        self.port = sock.getsockname()[1]
        self._listener = sock
        self.log.info("agente escutando em %s:%d", self.host, self.port)

    def serve_forever(self) -> None:
        """Aceita conexões até stop() ser chamado e espera as threads delas terminarem."""
        if self._listener is None:
            self.open()
        assert self._listener is not None
        try:
            while not self._stop.is_set():
                try:
                    conn, addr = self._listener.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break
                self._abrir_conexao(conn, addr)
        finally:
            self._listener.close()
            self._aguardar_conexoes()
            self.log.info("agente parou de escutar")

    def _abrir_conexao(self, conn: socket.socket, addr: tuple) -> None:
        """Entrega a conexão recém-aceita a uma thread própria, se houver espaço."""
        if not self._pendentes.acquire(blocking=False):
            self.log.warning("conexão de %s:%s descartada: muitas conexões pendentes", addr[0], addr[1])
            conn.close()
            return
        thread = threading.Thread(
            target=self._atender, args=(conn, addr), name=f"agente-conexao-{addr[1]}", daemon=True
        )
        with self._lock:
            self._conexoes[thread] = conn
        thread.start()

    def _atender(self, conn: socket.socket, addr: tuple) -> None:
        """Thread de uma conexão: TLS, disputa pela vaga e, se a conseguir, a sessão."""
        pendente = True
        try:
            cifrado = self._negociar_tls(conn, addr)
            if cifrado is None:
                return
            conn = cifrado
            if not self._vaga.acquire(timeout=ESPERA_PELA_VAGA):
                self._recusar(cifrado, addr)
                return
            try:
                sessao = Session(
                    cifrado, addr, self.handlers, self.log, self._secret, self.auth_timeout,
                    self.observador, workers=self.config.workers_sessao, fila_max=self.config.fila_max,
                )
                with self._lock:
                    if self._stop.is_set():
                        return
                    self._session = sessao
                self._pendentes.release()
                pendente = False
                sessao.run()
            finally:
                with self._lock:
                    self._session = None
                self._vaga.release()
        finally:
            if pendente:
                self._pendentes.release()
            conn.close()
            with self._lock:
                self._conexoes.pop(threading.current_thread(), None)

    def _negociar_tls(self, conn: socket.socket, addr: tuple) -> ssl.SSLSocket | None:
        """Faz o handshake TLS com o cliente recém-aceito, dentro de um prazo.

        O prazo (o mesmo do handshake de autenticação) impede que um cliente mudo, ou que
        fale texto claro, prenda a conexão para sempre. Devolve o socket cifrado, ou None
        se o handshake falhou (a conexão é fechada).
        """
        try:
            conn.settimeout(self.auth_timeout)
            cifrado = self._contexto_tls.wrap_socket(conn, server_side=True, do_handshake_on_connect=False)
            with self._lock:  # a partir daqui o stop() consegue interromper o handshake
                self._conexoes[threading.current_thread()] = cifrado
        except (ssl.SSLError, OSError) as exc:
            self.log.warning("handshake TLS falhou com %s:%s: %s", addr[0], addr[1], exc)
            conn.close()
            return None
        try:
            cifrado.do_handshake()
        except (ssl.SSLError, OSError) as exc:
            self.log.warning("handshake TLS falhou com %s:%s: %s", addr[0], addr[1], exc)
            cifrado.close()
            return None
        cifrado.settimeout(None)
        return cifrado

    def _recusar(self, conn: ssl.SSLSocket, addr: tuple) -> None:
        """Avisa um segundo controlador de que o agente está ocupado, e registra no log.

        O motivo não diz quem está conectado: quem recebe ainda não se autenticou.
        """
        with self._lock:
            atual = self._session.origem if self._session else "outro controlador"
        self.log.warning("conexão de %s:%s recusada: o agente já atende %s", addr[0], addr[1], atual)
        try:
            conn.settimeout(ESPERA_PELA_VAGA)
            send_msg(conn, make_event(Acao.BYE, {"motivo": MOTIVO_OCUPADO}))
            conn.recv(1)  # espera o outro lado fechar, para o aviso não se perder
        except OSError:
            pass

    def _aguardar_conexoes(self) -> None:
        """Espera, com prazo, as threads de conexão terminarem."""
        with self._lock:
            threads = list(self._conexoes)
        fim = time.monotonic() + PRAZO_DE_ENCERRAMENTO
        for thread in threads:
            if thread.ident is not None:
                thread.join(max(0.0, fim - time.monotonic()))

    def stop(self) -> None:
        """Para o servidor e derruba a sessão ativa. Seguro para chamar de
        outra thread (é o kill switch) e não espera as threads terminarem."""
        self._stop.set()
        with self._lock:
            sessao = self._session
            conexoes = list(self._conexoes.values())
        if sessao is not None:
            sessao.close()
        for conn in conexoes:  # as que ainda estão no handshake ou sendo recusadas
            try:
                socket.socket.shutdown(conn, socket.SHUT_RDWR)
            except OSError:
                pass
