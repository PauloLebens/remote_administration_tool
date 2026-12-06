"""Captura de tela (RF9 e RF10): o tratador SCREENSHOT, a regra do indicador visivel e o comando
`tela` do console. Nenhum teste le a tela real: a captura passa por um backend falso.
Rodar: PYTHONPATH=src python -m unittest discover -s tests
"""

import base64
import io
import tempfile
import threading
import unittest
from pathlib import Path

from PIL import Image

from agent.handlers.screen_handler import LARGURA_MAX, QUALIDADE, ScreenHandlers
from agent.server import AgentServer
from controller.connection import Connection
from controller.controller import decodificar_captura, executar
from controller.transfer import TransferError
from shared.config import AgentConfig, ControllerConfig
from shared.protocol import Acao, make_command
from test_input import FalsoObservador
from tls_helper import CONTEXTO, verificador

SECRET = "segredo-de-teste"


class FalsaCaptura:
    """CapturaBackend que desenha um degrade e anota os pedidos. So existe o monitor 1."""

    def __init__(self, largura=800, altura=600):
        self.largura, self.altura = largura, altura
        self.pedidos = []

    def capturar(self, monitor):
        self.pedidos.append(monitor)
        if monitor != 1:
            raise ValueError(f"'monitor' deve ser de 1 a 1 (recebido: {monitor})")
        pixels = bytearray()
        for y in range(self.altura):
            for x in range(self.largura):
                pixels += bytes((x * 255 // self.largura, y * 255 // self.altura, 128))
        return self.largura, self.altura, bytes(pixels)


def msg(**args):
    return make_command(Acao.SCREENSHOT, args)


def abrir(dados_base64):
    return Image.open(io.BytesIO(base64.b64decode(dados_base64)))


class TratadorTests(unittest.TestCase):
    def setUp(self):
        self.captura = FalsaCaptura()
        self.h = ScreenHandlers(self.captura)

    def test_devolve_um_jpeg_valido_com_o_tamanho_original(self):
        r = self.h.screenshot(msg())
        self.assertEqual(r["formato"], "jpeg")
        self.assertEqual((r["largura_original"], r["altura_original"]), (800, 600))
        imagem = abrir(r["dados"])
        self.assertEqual(imagem.format, "JPEG")
        self.assertEqual(imagem.size, (r["largura"], r["altura"]))

    def test_so_reduz_nunca_amplia(self):
        r = self.h.screenshot(msg(largura_max=400))
        self.assertEqual((r["largura"], r["altura"]), (400, 300))
        r = self.h.screenshot(msg(largura_max=3000))
        self.assertEqual((r["largura"], r["altura"]), (800, 600))

    def test_qualidade_menor_gera_arquivo_menor(self):
        baixa = len(self.h.screenshot(msg(qualidade=10))["dados"])
        alta = len(self.h.screenshot(msg(qualidade=95))["dados"])
        self.assertLess(baixa, alta)

    def test_argumentos_fora_da_faixa_sao_recusados_antes_de_capturar(self):
        casos = (
            {"largura_max": LARGURA_MAX[0] - 1}, {"largura_max": LARGURA_MAX[1] + 1},
            {"qualidade": QUALIDADE[0] - 1}, {"qualidade": QUALIDADE[1] + 1},
            {"monitor": 0}, {"largura_max": "grande"}, {"qualidade": True}, {"largura_max": 640.5},
        )
        for args in casos:
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.h.screenshot(msg(**args))
        self.assertEqual(self.captura.pedidos, [])

    def test_monitor_que_nao_existe_e_recusado_pelo_backend(self):
        with self.assertRaisesRegex(ValueError, "monitor"):
            self.h.screenshot(msg(monitor=2))

    def test_resposta_cabe_no_limite_do_protocolo(self):
        from shared.protocol import MAX_MESSAGE_SIZE

        grande = ScreenHandlers(FalsaCaptura(1920, 1080))
        r = grande.screenshot(msg(largura_max=3840, qualidade=95))
        self.assertLess(len(r["dados"]), MAX_MESSAGE_SIZE // 2)


class ServidorCase(unittest.TestCase):
    com_observador = True
    com_captura = True

    def setUp(self):
        self.captura = FalsaCaptura(320, 200)
        self.server = AgentServer(
            AgentConfig(host="127.0.0.1", porta=0), secret=SECRET, contexto_tls=CONTEXTO,
            observador=FalsoObservador([]) if self.com_observador else None,
            captura=self.captura if self.com_captura else None,
        )
        self.server.open()
        self.t = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.t.start()
        self.addCleanup(self.t.join, 5)
        self.addCleanup(self.server.stop)

    def conecta(self):
        c = Connection("127.0.0.1", self.server.port, secret=SECRET, verificador=verificador())
        c.connect()
        self.addCleanup(c.close)
        return c


class RedeTests(ServidorCase):
    def test_o_controlador_recebe_a_imagem_pela_rede(self):
        r = self.conecta().request(Acao.SCREENSHOT, {"largura_max": 160})
        self.assertEqual(r["status"], "ok")
        self.assertEqual(abrir(r["resultado"]["dados"]).size, (160, 100))

    def test_erro_do_backend_vira_resposta_de_erro_e_a_sessao_continua(self):
        c = self.conecta()
        r = c.request(Acao.SCREENSHOT, {"monitor": 2})
        self.assertEqual(r["status"], "erro")
        self.assertEqual(c.request(Acao.ECHO, {"a": 1})["status"], "ok")


class SemIndicadorTests(ServidorCase):
    com_observador = False

    def test_sem_indicador_a_captura_nem_existe(self):  # observacao do RF8/RF9 do enunciado
        self.assertNotIn(Acao.SCREENSHOT, self.server.handlers)
        r = self.conecta().request(Acao.SCREENSHOT, {})
        self.assertEqual(r["status"], "erro")
        self.assertIn("ação desconhecida", r["erro"])
        self.assertEqual(self.captura.pedidos, [])


class SemBackendTests(ServidorCase):
    com_captura = False

    def test_com_indicador_mas_sem_backend_tambem_nao_registra(self):
        self.assertNotIn(Acao.SCREENSHOT, self.server.handlers)


class ConsoleTests(ServidorCase):
    def test_comando_tela_grava_o_jpeg(self):
        c = self.conecta()
        with tempfile.TemporaryDirectory() as pasta:
            destino = Path(pasta) / "captura.jpg"
            texto = executar(c, f'tela "{destino}"')
            self.assertIn("tela salva em", texto)
            self.assertIn("original 320x200", texto)
            with Image.open(destino) as imagem:
                self.assertEqual(imagem.format, "JPEG")

    def test_sem_arquivo_grava_na_pasta_de_downloads(self):
        c = self.conecta()
        with tempfile.TemporaryDirectory() as pasta:
            executar(c, "tela", config=ControllerConfig(pasta_downloads=pasta))
            self.assertTrue((Path(pasta) / "tela.jpg").exists())

    def test_argumentos_demais_mostram_o_uso(self):
        self.assertEqual(executar(self.conecta(), "tela a.jpg b.jpg"), "uso: tela [arquivo.jpg]")


class CapturaRealTests(unittest.TestCase):
    """A captura de verdade, so le a tela (nao mexe em mouse nem teclado)."""

    def setUp(self):
        from agent.so.captura import CapturaIndisponivel, CapturaMss

        try:
            self.captura = CapturaMss()
        except CapturaIndisponivel as exc:  # ambiente sem tela (CI)
            self.skipTest(f"sem tela para capturar: {exc}")

    def test_devolve_pixels_do_tamanho_declarado(self):
        largura, altura, pixels = self.captura.capturar(1)
        self.assertGreater(largura, 0)
        self.assertEqual(len(pixels), largura * altura * 3)

    def test_monitor_inexistente_e_recusado(self):
        with self.assertRaisesRegex(ValueError, "monitor"):
            self.captura.capturar(99)

    def test_funciona_de_outra_thread(self):
        resultado = []
        t = threading.Thread(target=lambda: resultado.append(self.captura.capturar(1)))
        t.start()
        t.join(10)
        self.assertEqual(len(resultado), 1)


class DecodificarTests(unittest.TestCase):
    def test_recusa_formato_desconhecido_e_base64_invalido(self):
        with self.assertRaises(TransferError):
            decodificar_captura({"formato": "png", "dados": ""})
        with self.assertRaises(TransferError):
            decodificar_captura({"formato": "jpeg", "dados": "isso nao e base64!"})
        with self.assertRaises(TransferError):
            decodificar_captura({"formato": "jpeg"})


if __name__ == "__main__":
    unittest.main()
