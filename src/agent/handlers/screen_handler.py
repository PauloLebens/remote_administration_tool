"""SCREENSHOT (RF9 e RF10): o agente envia uma imagem da tela sob demanda.

A tela continua e so o controlador pedindo imagens em sequencia: cada pedido e uma captura
nova, comprimida em JPEG. Nao ha fluxo escondido nem captura por conta propria do agente.

Este modulo so valida o pedido e comprime a imagem; quem le a tela e um CapturaBackend
(agent/so/captura.py). Os argumentos vem da rede, entao tudo e conferido antes de capturar.

Estes tratadores so existem quando o agente tem um indicador visivel (ver agent/server.py):
a captura de tela existe somente dentro de uma sessao visivel e consentida (observacao do
RF8 e RF9 do enunciado). A imagem nunca e gravada em disco no agente, e cada pedido aparece
no log como qualquer outro comando.
"""

from __future__ import annotations

import base64
import io
from typing import Any

from PIL import Image

from agent.handlers.args import inteiro
from agent.so.captura import CapturaBackend
from shared.protocol import Acao

LARGURA_MAX = (160, 3840)
LARGURA_PADRAO = 1280
QUALIDADE = (10, 95)
QUALIDADE_PADRAO = 60
MONITORES_MAX = 16


class ScreenHandlers:
    """Tratador da acao SCREENSHOT, sobre um CapturaBackend."""

    def __init__(self, backend: CapturaBackend) -> None:
        """`backend` e quem realmente le a tela (o real, ou um falso nos testes)."""
        self.backend = backend

    def registrar(self, handlers: dict[str, Any]) -> None:
        """Registra a acao no dicionario de tratadores do servidor."""
        handlers[Acao.SCREENSHOT] = self.screenshot

    def screenshot(self, msg: dict[str, Any]) -> dict[str, Any]:
        """SCREENSHOT: captura um monitor e devolve a imagem em JPEG, em base64.

        Argumentos opcionais: `monitor` (1 e o principal), `largura_max` (a imagem so e
        reduzida, nunca ampliada) e `qualidade` do JPEG. Devolve tambem o tamanho original,
        para o controlador saber a escala e poder mapear posicoes da imagem para a tela.
        """
        args = msg.get("args") or {}
        monitor = inteiro(args, "monitor", 1, minimo=1, maximo=MONITORES_MAX)
        largura_max = inteiro(args, "largura_max", LARGURA_PADRAO, minimo=LARGURA_MAX[0], maximo=LARGURA_MAX[1])
        qualidade = inteiro(args, "qualidade", QUALIDADE_PADRAO, minimo=QUALIDADE[0], maximo=QUALIDADE[1])

        largura, altura, pixels = self.backend.capturar(monitor)
        imagem = Image.frombytes("RGB", (largura, altura), pixels)
        if largura > largura_max:
            nova_altura = max(1, round(altura * largura_max / largura))
            imagem = imagem.resize((largura_max, nova_altura), Image.Resampling.BILINEAR)

        saida = io.BytesIO()
        imagem.save(saida, format="JPEG", quality=qualidade)
        return {
            "formato": "jpeg",
            "largura": imagem.width,
            "altura": imagem.height,
            "largura_original": largura,
            "altura_original": altura,
            "monitor": monitor,
            "dados": base64.b64encode(saida.getvalue()).decode("ascii"),
        }
