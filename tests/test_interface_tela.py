"""Aba Tela remota (mouse e teclado) com o Qt sem tela e um backend falso: nada mexe no mouse
real. Rodar: PYTHONPATH=src python -m unittest discover -s tests
"""

import unittest

from test_input import FalsoBackend, FalsoObservador
from test_interface import SEM_QT, InterfaceCase, bombear

if not SEM_QT:
    from controller.ui.abas.tela import SEM_CAPTURA, TelaRemota, descrever_entrada


class TelaCase(InterfaceCase):
    def setUp(self):
        self.be = FalsoBackend()
        self.entrada, self.observador = self.be, FalsoObservador([])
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

    def test_avisa_que_nao_ha_captura_de_tela(self):
        from PySide6.QtWidgets import QLabel

        self.assertIn(SEM_CAPTURA, [r.text() for r in self.tela.findChildren(QLabel)])

    def test_desconectado_nada_e_enviado(self):
        self.server.stop()
        self.assertTrue(bombear(lambda: not self.tela.botao_clicar.isEnabled()))
        self.tela.clicar()
        bombear(timeout=0.3)
        self.assertEqual((self.be.chamadas, self.registro()), ([], ""))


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
