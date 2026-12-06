"""EXEC (RF2): roda um comando de shell no agente e devolve saída e código de saída.

Pontos de robustez:
  - timeout: o comando é morto, com seus filhos, se passar do prazo;
  - stdin fechado: um comando que pergunta algo não trava esperando teclado;
  - saída limitada: um `yes` da vida não esgota a memória do agente (o excesso
    é lido e descartado, para o processo não bloquear num pipe cheio);
  - fim da sessão: o que ainda estiver rodando é morto junto com os filhos, para o
    kill switch não deixar processo órfão.
"""

from __future__ import annotations

import codecs
import contextlib
import locale
import logging
import os
import signal
import subprocess
import threading
import time
from typing import Any, Callable, ContextManager, Iterator

from shared.config import AgentConfig

log = logging.getLogger("agente.exec")


class _Capture(threading.Thread):
    """Lê um pipe até o fim, guardando no máximo `limit` bytes."""

    def __init__(self, stream, limit: int) -> None:
        """`stream` é o pipe a drenar; `limit`, o máximo de bytes guardados."""
        super().__init__(daemon=True)
        self.stream, self.limit = stream, limit
        self.buf = bytearray()
        self.total = 0

    def run(self) -> None:
        """Lê o pipe até o fim. Continua lendo (e descartando) depois do limite: se parasse,
        o processo travaria escrevendo num pipe cheio.
        """
        with self.stream:
            while chunk := self.stream.read1(65536):
                self.total += len(chunk)
                room = self.limit - len(self.buf)
                if room > 0:
                    self.buf += chunk[:room]

    @property
    def truncated(self) -> bool:
        """True se o processo escreveu mais do que o limite guardado."""
        return self.total > self.limit


def _decode(data: bytes) -> str:
    """UTF-8 se for UTF-8; senão a codificação do console: no Windows a OEM (ex.: cp850),
    que é a do prompt e dos programas do sistema, e não a das janelas (cp1252).
    final=False tolera um caractere cortado no fim por causa do limite de saída."""
    try:
        return codecs.getincrementaldecoder("utf-8")("strict").decode(data, final=False)
    except UnicodeDecodeError:
        alternativa = "oem" if os.name == "nt" else locale.getpreferredencoding(False)
        return data.decode(alternativa, errors="replace")


def _ambiente() -> dict[str, str] | None:
    """Ambiente do comando. No Windows pede UTF-8 aos programas em Python, que num pipe
    escreveriam em cp1252; quem já definiu PYTHONIOENCODING continua valendo.
    """
    if os.name != "nt":
        return None
    return {"PYTHONIOENCODING": "utf-8", **os.environ}


def _kill_tree(proc: subprocess.Popen) -> None:
    """Mata o shell e os processos que ele criou."""
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, check=False
        )
        return
    try:
        os.killpg(proc.pid, signal.SIGKILL)  # o grupo foi criado em run_command
    except (ProcessLookupError, PermissionError):
        proc.kill()


def run_command(
    cmd: str,
    timeout: float,
    max_output: int,
    acompanhar: Callable[[subprocess.Popen], ContextManager[None]] | None = None,
) -> dict[str, Any]:
    """Executa `cmd` num shell, com timeout e captura limitada de stdout/stderr, e devolve o
    dicionário de resultado. Ao estourar o prazo mata a árvore inteira de processos.

    `acompanhar` recebe o processo recém-criado e envolve a espera por ele, para quem chama
    poder interrompê-lo.
    """
    popen_kw: dict[str, Any] = (
        {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
        if os.name == "nt"
        else {"start_new_session": True}  # grupo próprio, para matar a árvore inteira
    )
    inicio = time.monotonic()
    proc = subprocess.Popen(
        cmd,
        shell=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=_ambiente(),
        **popen_kw,
    )
    out, err = _Capture(proc.stdout, max_output), _Capture(proc.stderr, max_output)
    out.start()
    err.start()

    expirou = False
    with acompanhar(proc) if acompanhar else contextlib.nullcontext():
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            expirou = True
            _kill_tree(proc)
            proc.wait()
    # Um filho em segundo plano pode manter o pipe aberto; não esperamos por ele.
    out.join(2)
    err.join(2)

    return {
        "stdout": _decode(bytes(out.buf)),
        "stderr": _decode(bytes(err.buf)),
        "codigo": proc.returncode,  # negativo no POSIX = morto por esse sinal
        "expirou": expirou,
        "truncado": out.truncated or err.truncated,
        "tempo_s": round(time.monotonic() - inicio, 3),
    }


class ExecHandler:
    """Tratador da ação EXEC (RF2) com os limites vindos da configuração do agente.

    Existe como classe para receber os limites pelo construtor em vez de ler constantes
    de módulo: assim a configuração do usuário vale, e os testes podem injetar valores.
    """

    def __init__(self, timeout_padrao: float, timeout_max: float, saida_max: int) -> None:
        """`timeout_padrao` vale quando o pedido não diz; `timeout_max` é o teto absoluto;
        `saida_max` é o máximo de bytes guardados em cada um de stdout e stderr.
        """
        self.timeout_padrao = timeout_padrao
        self.timeout_max = timeout_max
        self.saida_max = saida_max
        # Vários workers executam comandos ao mesmo tempo: o conjunto abaixo e a marca
        # `_aceitando` só são lidos e alterados com o lock (região crítica).
        self._lock = threading.Lock()
        self._em_andamento: set[subprocess.Popen] = set()
        self._aceitando = True

    def abrir(self) -> None:
        """Chamado no começo de cada sessão: volta a aceitar comandos."""
        with self._lock:
            self._aceitando = True

    def interromper(self) -> None:
        """Mata o que estiver rodando, com os filhos, e o que tentar começar depois disso."""
        with self._lock:
            self._aceitando = False
            processos = list(self._em_andamento)
        for proc in processos:
            if proc.poll() is None:
                log.warning("EXEC interrompido: encerrando o processo %d e os filhos", proc.pid)
                _kill_tree(proc)

    @contextlib.contextmanager
    def _acompanhar(self, proc: subprocess.Popen) -> Iterator[None]:
        """Registra o processo enquanto ele roda. Se a sessão já acabou, mata-o na hora."""
        with self._lock:
            aceitando = self._aceitando
            if aceitando:
                self._em_andamento.add(proc)
        if not aceitando:
            _kill_tree(proc)
        try:
            yield
        finally:
            with self._lock:
                self._em_andamento.discard(proc)

    @classmethod
    def de_config(cls, config: AgentConfig) -> ExecHandler:
        """Cria o tratador com os limites `exec_*` da configuração do agente."""
        return cls(config.exec_timeout_padrao, config.exec_timeout_max, config.exec_saida_max)

    def handle(self, msg: dict[str, Any]) -> dict[str, Any]:
        """Valida `cmd` e `timeout`, executa e registra o desfecho no log.

        Argumento inválido levanta ValueError, que vira resposta de erro. Um timeout
        pedido acima do teto é reduzido ao teto, sem erro.
        """
        args = msg.get("args") or {}
        cmd = args.get("cmd")
        if not isinstance(cmd, str) or not cmd.strip():
            raise ValueError("'cmd' deve ser um texto não vazio")
        timeout = args.get("timeout", self.timeout_padrao)
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
            raise ValueError("'timeout' deve ser um número positivo (segundos)")
        timeout = min(float(timeout), self.timeout_max)

        resultado = run_command(cmd, timeout, self.saida_max, self._acompanhar)
        log.info(
            "EXEC terminou: codigo=%s expirou=%s truncado=%s tempo=%.2fs",
            resultado["codigo"], resultado["expirou"], resultado["truncado"], resultado["tempo_s"],
        )
        return resultado
