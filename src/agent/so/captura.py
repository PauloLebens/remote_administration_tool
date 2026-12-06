"""Interface de captura de tela, independente de sistema operacional (RF9 e RF10).

Quem valida e comprime a imagem (agent/handlers/screen_handler.py) so conhece esta
interface. A implementacao real usa a biblioteca mss, e nos testes entra uma falsa: assim
nenhum teste depende de haver uma tela.
"""

from __future__ import annotations

from typing import Protocol


class CapturaIndisponivel(RuntimeError):
    """Nao ha como capturar a tela (ex.: sessao sem ambiente grafico)."""


class CapturaBackend(Protocol):
    """O que o agente precisa do sistema operacional para ler a tela."""

    def capturar(self, monitor: int) -> tuple[int, int, bytes]:
        """Le o `monitor` (1 e o principal) e devolve (largura, altura, pixels RGB).

        Levanta ValueError se o monitor nao existe e OSError se a leitura falha.
        """


class CapturaMss:
    """Captura real, com a biblioteca mss.

    Cada leitura abre e fecha o seu proprio contexto: os identificadores graficos do mss
    pertencem a thread que os criou, e as leituras rodam nas threads de trabalho da sessao.
    """

    def __init__(self) -> None:
        """Confere na criacao se ha tela para ler, para o agente avisar logo e nao so no
        primeiro pedido. Levanta CapturaIndisponivel se nao houver.
        """
        try:
            import mss  # noqa: F401  (so para confirmar que a biblioteca existe)
        except ImportError as exc:
            raise CapturaIndisponivel(f"biblioteca mss ausente: {exc}") from exc
        try:
            self.capturar(1)
        except (OSError, ValueError) as exc:
            raise CapturaIndisponivel(str(exc)) from exc

    def capturar(self, monitor: int) -> tuple[int, int, bytes]:
        """Le um monitor inteiro. Devolve (largura, altura, pixels RGB)."""
        import mss
        from mss.exception import ScreenShotError

        try:
            abrir = getattr(mss, "MSS", None) or mss.mss  # mss.mss e o nome antigo
            with abrir() as tela:
                total = len(tela.monitors) - 1  # o indice 0 junta todos os monitores
                if not 1 <= monitor <= total:
                    raise ValueError(f"'monitor' deve ser de 1 a {total} (recebido: {monitor})")
                imagem = tela.grab(tela.monitors[monitor])
                return imagem.width, imagem.height, bytes(imagem.rgb)
        except ScreenShotError as exc:
            raise OSError(f"nao foi possivel capturar a tela: {exc}") from exc
