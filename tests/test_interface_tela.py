"""Aba Tela remota (mouse e teclado) com o Qt sem tela e um backend falso: nada mexe no mouse
real. Rodar: PYTHONPATH=src python -m unittest discover -s tests
"""

import unittest

from test_captura import FalsaCaptura
from test_input import FalsoBackend, FalsoObservador
from test_interface import SEM_QT, InterfaceCase, bombear

if not SEM_QT:
    from controller.ui.abas.tela import (
        SEM_CAPTURA_NO_AGENTE, TEXTO_SEM_IMAGEM, TelaRemota, descrever_entrada, teclas_do_botao,
    )


class TelaCase(InterfaceCase):
    com_captura = False

    def setUp(self):
        self.be = FalsoBackend()
        self.entrada, self.observador = self.be, FalsoObservador([])
        self.captura = FalsaCaptura(320, 200) if self.com_captura else None
        super().setUp()
        self.conectar()
        self.tela = self.aba(TelaRemota)

    def registro(self):
        return self.tela.registro.toPlainText()

    def esperar_entradas(self, quantas):
        self.assertTrue(bombear(lambda: self.registro().count("—") >= quantas), self.registro())


class TelaTests(TelaCase):
    def test_mouse_chega_ao_agente_na_ordem_dos_cliques(self):
        for n in range(15):
            self.tela.campo_x.setValue(n)
            self.tela.campo_y.setValue(n * 2)
            self.tela.botao_absoluto.click()
        self.tela.escolha_botao.setCurrentIndex(2)
        self.tela.caixa_duplo.setChecked(True)
        self.tela.botao_clicar.click()
        self.tela.botao_descer.click()
        self.esperar_entradas(17)
        self.assertEqual(
            self.be.chamadas,
            [("abs", n, n * 2) for n in range(15)] + [("clicar", "dir", True), ("rolar", 0, -3)],
        )
        self.assertEqual(self.tela.rotulo_cursor.text(), "cursor: (14, 28)")

    def test_movimento_relativo(self):
        self.tela.campo_x.setValue(-5)
        self.tela.campo_y.setValue(7)
        self.tela.botao_relativo.click()
        self.esperar_entradas(1)
        self.assertEqual(self.be.chamadas, [("rel", -5, 7)])

    def test_texto_chega_ao_agente_mas_nao_aparece_no_registro(self):
        self.tela.campo_texto.setText("senha-secreta-123")
        self.tela.botao_digitar.click()
        self.esperar_entradas(1)
        self.assertEqual(self.be.chamadas, [("digitar", "senha-secreta-123")])
        self.assertEqual(self.tela.campo_texto.text(), "")
        self.assertIn("digitar (17 caracteres) — ok", self.registro())
        self.assertNotIn("senha-secreta", self.registro() + self.janela.painel_registro.toPlainText())

    def test_combinacoes(self):
        self.tela.botoes_combo["ctrl c"].click()
        self.tela.campo_combo.setText("ctrl+shift esc")
        self.tela.botao_combo.click()
        self.esperar_entradas(2)
        self.assertEqual(self.be.chamadas, [("combo", ("ctrl", "c")), ("combo", ("ctrl", "shift", "esc"))])

    def test_recusa_do_agente_aparece_no_registro(self):
        self.tela.campo_combo.setText("ctrll c")
        self.tela.botao_combo.click()
        self.esperar_entradas(1)
        self.assertIn("erro: ", self.registro())
        self.assertIn("tecla desconhecida", self.registro())
        self.assertEqual(self.be.chamadas, [])

    def test_agente_sem_captura_mostra_o_aviso_e_nao_liga_o_ao_vivo(self):
        self.tela.caixa_ao_vivo.setChecked(True)
        self.assertTrue(bombear(lambda: self.tela.imagem.text() == SEM_CAPTURA_NO_AGENTE), self.tela.imagem.text())
        self.assertFalse(self.tela.caixa_ao_vivo.isChecked())
        self.assertFalse(self.tela._relogio.isActive())

    def test_o_sistema_do_agente_chega_pelo_sysinfo(self):
        self.assertTrue(bombear(lambda: bool(self.tela._sistemas)), "o sistema do agente não chegou")

    def test_no_mac_os_atalhos_de_edicao_enviam_command(self):
        nome = self.tela.agente.nome
        self.tela._sistemas[nome] = "Darwin"
        self.tela._rotular_atalhos()
        self.assertEqual(self.tela.botoes_combo["ctrl c"].text(), "cmd+c")
        self.assertEqual(self.tela.botoes_combo["alt tab"].text(), "alt+tab")
        self.tela.botoes_combo["ctrl a"].click()
        self.esperar_entradas(1)
        self.assertEqual(self.be.chamadas, [("combo", ("cmd", "a"))])

    def test_desconectado_nada_e_enviado(self):
        self.server.stop()
        self.assertTrue(bombear(lambda: not self.tela.botao_clicar.isEnabled()))
        self.tela.clicar()
        bombear(timeout=0.3)
        self.assertEqual((self.be.chamadas, self.registro()), ([], ""))


class ImagemTests(TelaCase):
    com_captura = True

    def test_atualizar_mostra_a_tela_do_agente(self):
        self.assertEqual(self.tela.imagem.text(), TEXTO_SEM_IMAGEM)
        self.tela.botao_atualizar.click()
        self.assertTrue(bombear(lambda: self.tela._pixmap is not None), "a imagem não chegou")
        self.assertFalse(self.tela._pixmap.isNull())
        self.assertEqual((self.tela._pixmap.width(), self.tela._pixmap.height()), (320, 200))
        self.assertIn("320x200", self.tela.rotulo_tela.text())

    def test_ao_vivo_repete_os_pedidos_e_para_ao_desligar(self):
        self.tela.caixa_ao_vivo.setChecked(True)
        self.assertTrue(bombear(lambda: len(self.captura.pedidos) >= 3), "o modo ao vivo não repetiu")
        self.tela.caixa_ao_vivo.setChecked(False)
        bombear(timeout=0.3)  # deixa terminar um pedido que já estava no ar
        antes = len(self.captura.pedidos)
        bombear(timeout=1.0)
        self.assertEqual(len(self.captura.pedidos), antes)

    def test_nunca_ha_dois_pedidos_de_imagem_ao_mesmo_tempo(self):
        self.tela._pedindo = True
        self.tela.atualizar_tela()
        bombear(timeout=0.3)
        self.assertEqual(self.captura.pedidos, [])

    def test_ao_perder_a_conexao_o_ao_vivo_desliga_e_a_imagem_some(self):
        self.tela.botao_atualizar.click()
        self.assertTrue(bombear(lambda: self.tela._pixmap is not None))
        self.tela.caixa_ao_vivo.setChecked(True)
        self.server.stop()
        self.assertTrue(bombear(lambda: not self.tela.caixa_ao_vivo.isChecked()), "o ao vivo não parou")
        self.assertTrue(bombear(lambda: self.tela._pixmap is None))
        self.assertEqual(self.tela.imagem.text(), TEXTO_SEM_IMAGEM)


@unittest.skipIf(SEM_QT, SEM_QT or "")
class TeclasDoBotaoTests(unittest.TestCase):
    def test_so_o_macos_troca_ctrl_por_command(self):
        for combinacao in ("ctrl c", "ctrl v", "ctrl a"):
            self.assertEqual(teclas_do_botao(combinacao, "Darwin"), combinacao.replace("ctrl", "cmd"))
            for sistema in ("Windows", "Linux", None):
                self.assertEqual(teclas_do_botao(combinacao, sistema), combinacao)
        self.assertEqual(teclas_do_botao("alt tab", "Darwin"), "alt tab")  # só edição muda


@unittest.skipIf(SEM_QT, SEM_QT or "")
class DescricaoTests(unittest.TestCase):
    def test_descricoes(self):
        casos = (
            ("KEY", {"texto": "abc"}, "digitar (3 caracteres)"),
            ("KEY", {"combo": ["alt", "tab"]}, "teclas alt+tab"),
            ("MOUSE_MOVE", {"x": 1, "y": 2, "abs": True}, "mover para (1, 2)"),
            ("MOUSE_MOVE", {"x": 1, "y": 2, "abs": False}, "mover em (1, 2)"),
            ("MOUSE_CLICK", {"botao": "esq", "duplo": False}, "clique esq"),
            ("MOUSE_SCROLL", {"dy": -3, "dx": 0}, "rolar dy=-3"),
        )
        for acao, args, esperado in casos:
            self.assertEqual(descrever_entrada(acao, args), esperado)


if __name__ == "__main__":
    unittest.main()
