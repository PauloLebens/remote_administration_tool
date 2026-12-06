"""Uma sessão = um controlador conectado ao agente.

Quem faz o quê (cada caminho abaixo roda em thread diferente):

    socket -> leitura (a thread de `run`) -> ECHO e BYE: respondidos na hora
                                          -> fila de entrada, 1 thread: mouse e teclado, em ordem
                                          -> fila de trabalho, N threads: todo o resto
    qualquer thread -> _enviar (um lock só) -> socket

Só uma thread lê o socket. Várias escrevem nele, sempre pelo mesmo lock, para dois quadros
nunca se misturarem no fluxo de bytes.
"""

from __future__ import annotations

import json
import logging
import socket
import threading
from typing import Any, Callable, Protocol

from agent.command_executer_thread import FilaDeTrabalho
from shared.auth import make_nonce, verify_proof
from shared.protocol import (
    Acao, ProtocolError, Tipo, make_event, make_response, validate,
)
from shared.receiver import recv_msg
from shared.sender import send_msg

# Um tratador recebe a mensagem validada e devolve o `resultado` da resposta.
# Para sinalizar erro, basta levantar uma exceção (vira resposta com status "erro").
Handler = Callable[[dict[str, Any]], Any]

ACOES_IMEDIATAS = frozenset({Acao.ECHO})  # rápidas: a própria thread de leitura responde
ACOES_DE_ENTRADA = frozenset({Acao.MOUSE_MOVE, Acao.MOUSE_CLICK, Acao.MOUSE_SCROLL, Acao.KEY})
AGENTE_OCUPADO = "agente ocupado: muitas requisições pendentes"
PRAZO_DAS_FILAS = 1.0  # segundos que o encerramento espera por cada fila


class Observador(Protocol):
    """Quem precisa saber quando uma sessão autenticada começa e termina (o indicador visível)."""

    def sessao_iniciada(self, origem: str) -> None:
        """Chamada antes de o primeiro comando ser aceito; só volta quando o aviso já está
        visível. Se levantar exceção, a sessão é recusada.
        """

    def sessao_encerrada(self) -> None:
        """Chamada quando a sessão termina, por qualquer motivo."""


def _args_para_log(acao: str, args: Any) -> Any:
    """Argumentos como vão para o log.

    O texto digitado com KEY é omitido (fica só o tamanho): senão o log viraria um coletor
    de tudo que o operador digita na máquina, inclusive senhas, e a coleta de credenciais
    está na lista proibida da Seção 3. O comando em si continua registrado.
    """
    if acao == Acao.KEY and isinstance(args, dict) and isinstance(args.get("texto"), str):
        return {**args, "texto": f"<{len(args['texto'])} caracteres>"}
    return args


def _resumo(args: Any, limite: int = 300) -> str:
    """Argumentos em uma linha, cortados para não inundar o log (ex.: blocos de arquivo)."""
    texto = json.dumps(args, ensure_ascii=False, default=repr)
    return texto if len(texto) <= limite else f"{texto[:limite]}…(+{len(texto) - limite} caracteres)"


def _donos_interrompiveis(handlers: dict[str, Handler]) -> list[Any]:
    """Objetos donos de tratadores que têm `interromper()`: guardam trabalho em andamento que
    precisa parar junto com a sessão (os processos do EXEC, por exemplo).
    """
    donos: dict[int, Any] = {}
    for tratador in handlers.values():
        dono = getattr(tratador, "__self__", None)
        if callable(getattr(dono, "interromper", None)):
            donos[id(dono)] = dono
    return list(donos.values())


class Session:
    """Um controlador conectado ao agente, do handshake ao encerramento.

    `run` roda numa thread própria: autentica o controlador, lê os comandos e os distribui
    entre as filas. As falhas ficam isoladas aqui e nunca derrubam o agente.
    """
    def __init__(
        self,
        conn: socket.socket,
        addr: tuple,
        handlers: dict[str, Handler],
        log: logging.Logger,
        secret: str,
        auth_timeout: float = 10.0,
        observador: Observador | None = None,
        *,
        workers: int = 4,
        fila_max: int = 64,
    ) -> None:
        """`conn` é o socket já aceito e `addr` o endereço do controlador (usado em logs).
        `handlers` mapeia ação -> função; `secret` e `auth_timeout` controlam o handshake.
        `observador` (o indicador visível) é avisado quando a sessão começa e termina.
        `workers` é quantos comandos rodam ao mesmo tempo e `fila_max`, quantos podem esperar.
        """
        self.conn = conn
        self.origem = f"{addr[0]}:{addr[1]}"
        self.handlers = handlers
        self.log = log
        self._secret = secret
        self._auth_timeout = auth_timeout
        self.observador = observador
        self._indicador_ativo = False
        self._workers = workers
        self._fila_max = fila_max
        self._encerrando = threading.Event()
        self._lock_envio = threading.Lock()  # região crítica: a escrita no socket
        self._interrompiveis: list[Any] = []

    def run(self) -> None:
        """Autentica o controlador e o atende até ele sair, cair ou a sessão ser fechada.

        Ao sair, por qualquer motivo, interrompe o que estiver em andamento, para as filas e
        só então avisa o indicador visível de que o controle acabou.
        """
        self.log.info("conexão aceita de %s", self.origem)
        filas: list[FilaDeTrabalho] = []
        try:
            if not self._handshake():
                return
            if not self._iniciar_indicador():
                return
            self._abrir_recursos()
            entrada = FilaDeTrabalho("sessao-entrada", 1, self._fila_max, self.log)
            trabalho = FilaDeTrabalho("sessao-trabalho", self._workers, self._fila_max, self.log)
            filas = [entrada, trabalho]
            for fila in filas:
                fila.iniciar()
            while not self._encerrando.is_set():
                msg = recv_msg(self.conn)
                if msg is None:  # controlador encerrou de forma limpa
                    break
                validate(msg)
                if not self._despachar(msg, entrada, trabalho):
                    break
        except ProtocolError as exc:
            self.log.warning("%s enviou mensagem inválida: %s", self.origem, exc)
        except (ConnectionError, OSError) as exc:
            if self._encerrando.is_set():
                self.log.info("sessão com %s fechada localmente", self.origem)
            else:
                self.log.warning("conexão com %s interrompida: %s", self.origem, exc)
        except Exception:  # rede de segurança: a falha fica no log e só esta conexão cai
            self.log.exception("falha inesperada na sessão com %s", self.origem)
        finally:
            self.close()
            for fila in filas:
                if not fila.parar(PRAZO_DAS_FILAS):
                    self.log.warning("há comando de %s que não terminou a tempo", self.origem)
            self._encerrar_indicador()
            self.conn.close()
            self.log.info("sessão com %s encerrada", self.origem)

    def close(self) -> None:
        """Pede o fim da sessão, sem esperar. Pode ser chamado de qualquer thread (kill switch).

        Interrompe o trabalho em andamento e faz o shutdown do socket, o que acorda a thread
        de leitura; é ela que espera as filas pararem. Não espera nada aqui porque quem chama
        pode ser a thread da janela, da qual a entrada de mouse e teclado depende.
        """
        self._encerrando.set()
        for dono in self._interrompiveis:
            try:
                dono.interromper()
            except Exception:
                self.log.exception("falha ao interromper um comando de %s", self.origem)
        try:
            # shutdown do socket de base: o do SSLSocket desligaria a cifragem antes de
            # fechar, e uma resposta enviada nesse instante sairia em texto claro
            socket.socket.shutdown(self.conn, socket.SHUT_RDWR)
        except OSError:
            pass

    def _abrir_recursos(self) -> None:
        """Libera os tratadores que podem ser interrompidos para atender esta sessão."""
        donos = _donos_interrompiveis(self.handlers)
        for dono in donos:
            abrir = getattr(dono, "abrir", None)
            if callable(abrir):
                abrir()
        self._interrompiveis = donos

    def _iniciar_indicador(self) -> bool:
        """Avisa o observador de que a sessão começou, antes de aceitar qualquer comando.

        Se ele falhar (ou demorar demais), a sessão é recusada: sem o indicador visível não
        pode haver controle remoto (Seção 3). Sem observador, não há nada a avisar.
        """
        if self.observador is None:
            return True
        try:
            self.observador.sessao_iniciada(self.origem)
        except Exception:
            self.log.exception("indicador visível falhou; sessão de %s recusada", self.origem)
            return False
        self._indicador_ativo = True
        return True

    def _encerrar_indicador(self) -> None:
        """Avisa o observador de que a sessão terminou, se ele chegou a ser avisado do início."""
        if not self._indicador_ativo or self.observador is None:
            return
        self._indicador_ativo = False
        try:
            self.observador.sessao_encerrada()
        except Exception:
            self.log.exception("falha ao avisar o indicador visível do encerramento")

    def _handshake(self) -> bool:
        """Desafio-resposta. Nenhuma outra ação é aceita antes dele, e quem não
        responder a tempo é derrubado (senão uma conexão muda ocuparia o único
        lugar do agente)."""
        nonce = make_nonce()
        self.conn.settimeout(self._auth_timeout)
        try:
            send_msg(self.conn, make_event(Acao.DESAFIO, {"nonce": nonce}), self._lock_envio)
            msg = recv_msg(self.conn)
            if msg is None:
                self.log.warning("%s desconectou sem se autenticar", self.origem)
                return False
            validate(msg)
            if msg["tipo"] != Tipo.COMANDO or msg["acao"] != Acao.AUTH:
                self.log.warning(
                    "%s enviou %s antes de autenticar; conexão recusada", self.origem, msg["acao"]
                )
                send_msg(self.conn, make_response(msg, erro="autenticação necessária"), self._lock_envio)
                return False
            if not verify_proof(self._secret, nonce, (msg.get("args") or {}).get("prova")):
                self.log.warning("falha de autenticação de %s; conexão recusada", self.origem)
                send_msg(self.conn, make_response(msg, erro="credenciais inválidas"), self._lock_envio)
                return False
            send_msg(self.conn, make_response(msg, {"autenticado": True}), self._lock_envio)
        except socket.timeout:
            self.log.warning("%s não concluiu a autenticação a tempo", self.origem)
            return False
        self.conn.settimeout(None)
        self.log.info("%s autenticado", self.origem)
        return True

    def _despachar(self, msg: dict[str, Any], entrada: FilaDeTrabalho, trabalho: FilaDeTrabalho) -> bool:
        """Registra o comando no log (Seção 3) e o entrega a quem vai executá-lo.

        Roda na thread de leitura, então nunca faz trabalho lento. Com a fila cheia responde
        erro na hora. Devolve False quando o controlador pediu o fim da sessão (BYE).
        """
        self.log.info(
            "%s -> %s (id=%s) args=%s",
            self.origem, msg["acao"], msg["id"], _resumo(_args_para_log(msg["acao"], msg.get("args"))),
        )
        acao = msg["acao"]
        if msg["tipo"] != Tipo.COMANDO:
            self._enviar(make_response(msg, erro="o agente só aceita mensagens do tipo 'comando'"))
        elif acao == Acao.BYE:
            self._enviar(make_response(msg, {"encerrando": True}))
            return False
        elif (handler := self.handlers.get(acao)) is None:
            self._enviar(make_response(msg, erro=f"ação desconhecida: {acao}"))
        elif acao in ACOES_IMEDIATAS:
            self._executar(msg, handler)
        else:
            fila = entrada if acao in ACOES_DE_ENTRADA else trabalho
            if not fila.enfileirar(lambda: self._executar(msg, handler)):
                self.log.warning("%s recusado para %s: %s", acao, self.origem, AGENTE_OCUPADO)
                self._enviar(make_response(msg, erro=AGENTE_OCUPADO))
        return True

    def _executar(self, msg: dict[str, Any], handler: Handler) -> None:
        """Executa um comando e envia a resposta.

        Argumento inválido ou falha esperada viram resposta de erro. Um bug no tratador é
        logado com traceback e também vira resposta de erro, sem derrubar a sessão.
        """
        try:
            resp = make_response(msg, handler(msg))
        except (ValueError, OSError) as exc:  # recusa ou falha esperada: sem traceback
            self.log.warning("%s recusado/falhou para %s: %s: %s",
                             msg["acao"], self.origem, type(exc).__name__, exc)
            resp = make_response(msg, erro=f"{type(exc).__name__}: {exc}")
        except Exception as exc:  # um tratador com bug não derruba a sessão
            self.log.exception("falha inesperada ao executar %s", msg["acao"])
            resp = make_response(msg, erro=f"{type(exc).__name__}: {exc}")
        self._enviar(resp)

    def _enviar(self, resp: dict[str, Any]) -> None:
        """Envia uma resposta pelo lock de escrita. Depois do fim da sessão, é descartada."""
        if self._encerrando.is_set():
            return
        try:
            try:
                send_msg(self.conn, resp, self._lock_envio)
            except ProtocolError as exc:  # resposta maior que o limite do protocolo
                self.log.warning("resposta de %s para %s não enviada: %s", resp["acao"], self.origem, exc)
                send_msg(self.conn, make_response(resp, erro=str(exc)), self._lock_envio)
        except OSError as exc:
            if not self._encerrando.is_set():
                self.log.warning("falha ao responder a %s: %s", self.origem, exc)
                self.close()
