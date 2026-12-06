"""Interface do controlador com o Qt em modo sem tela: janela, conexão e visão geral. A rede é
real (agente em 127.0.0.1); nada depende da tela nem de fontes instaladas.
Rodar: PYTHONPATH=src python -m unittest discover -s tests
"""

import logging
import os
import socket
import threading
import time
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")  # antes de criar o QApplication

try:
    from PySide6.QtWidgets import QApplication

    from controller.ui.abas.visao_geral import AVISO_DO_AGENTE, VisaoGeral, formatar_duracao
    from controller.ui.dialogos import DialogoConectar, DialogoConfianca, em_duas_linhas
    from controller.ui.estilo import aplicar
    from controller.ui.janela import JanelaControlador

    app = QApplication.instance() or QApplication([])
    SEM_QT = None
except Exception as exc:  # ambiente sem Qt utilizável
    SEM_QT = f"Qt indisponível: {exc}"

from agent.server import AgentServer
from shared.config import AgentConfig, ControllerConfig
from tls_helper import CONTEXTO, FINGERPRINT, verificador

SECRET = "segredo-de-teste"
LOG = logging.getLogger("teste.interface")
LOG.setLevel(logging.INFO)
LOG.addHandler(logging.NullHandler())
LOG.propagate = False


def bombear(ate=lambda: False, timeout=8.0):
    """Processa os eventos do Qt até `ate()` valer ou o prazo acabar."""
    fim = time.monotonic() + timeout
    while time.monotonic() < fim:
        app.processEvents()
        if ate():
            return True
        time.sleep(0.005)
    return ate()


@unittest.skipIf(SEM_QT, SEM_QT or "")
class InterfaceCase(unittest.TestCase):
    """Uma janela e um agente de verdade. `self.confirmacoes` guarda o que foi perguntado."""

    config: dict = {}
    entrada = None
    observador = None
    captura = None

    def setUp(self):
        self.server = AgentServer(
            AgentConfig(host="127.0.0.1", porta=0), secret=SECRET, contexto_tls=CONTEXTO,
            entrada=self.entrada, observador=self.observador, captura=self.captura,
        )
        self.server.open()
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.thread.join, 5)
        self.addCleanup(self.server.stop)
        self.confirmacoes, self.resposta_confirmacao = [], True
        self.janela = JanelaControlador(
            ControllerConfig(**self.config), log=LOG, verificador=verificador(), confirmar=self._confirmar
        )
        self.addCleanup(self.janela.deleteLater)
        self.addCleanup(self.janela.close)

    def _confirmar(self, titulo, texto):
        self.confirmacoes.append((titulo, texto))
        return self.resposta_confirmacao

    def conectar(self, nome="lab", segredo=SECRET):
        self.janela.conectar("127.0.0.1", self.server.port, nome, segredo)
        self.assertTrue(bombear(lambda: self.janela.selecionado == nome), "não conectou")

    def aba(self, classe):
        for i in range(self.janela.abas.count()):
            if isinstance(self.janela.abas.widget(i), classe):
                return self.janela.abas.widget(i)
        self.fail(f"aba {classe.__name__} não encontrada")


class JanelaTests(InterfaceCase):
    def test_abre_sem_agente(self):
        aplicar(app)
        self.janela.show()
        bombear(timeout=0.2)
        self.assertEqual(self.janela.pilha.currentIndex(), 0)
        self.assertEqual(self.janela.rotulo_sessao.text(), "Sem sessão ativa")
        self.assertFalse(self.janela.botao_desconectar.isEnabled())

    def test_conecta_mostra_o_sysinfo_e_o_que_o_agente_exibe(self):
        self.conectar()
        visao = self.aba(VisaoGeral)
        self.assertTrue(bombear(lambda: visao.valores["Máquina"].text() != "—"))
        self.assertEqual(visao.valores["Máquina"].text(), socket.gethostname())
        self.assertIn("núcleos", visao.rotulo_cpu.text())
        self.assertGreater(visao.layout_discos.count(), 0)
        self.assertEqual(visao.rotulo_aviso.text(), AVISO_DO_AGENTE)
        self.assertRegex(visao.rotulo_controlador.text(), r"127\.0\.0\.1:\d+")
        self.assertIn(FINGERPRINT, "".join(visao.rotulo_fingerprint.text().split()))
        self.assertIn("lab", self.janela.lista.item(0).text())
        self.assertTrue(bombear(lambda: self.janela.rotulo_latencia.text().endswith("ms")))

    def test_registro_mostra_os_comandos(self):
        self.conectar()
        self.assertTrue(bombear(
            lambda: "enviado SYSINFO a 127.0.0.1" in self.janela.painel_registro.toPlainText()
        ))
        self.assertNotIn(SECRET, self.janela.painel_registro.toPlainText())

    def test_segredo_errado_mostra_erro_e_nao_lista_o_agente(self):
        self.janela.conectar("127.0.0.1", self.server.port, "lab", "segredo-errado!!")
        self.assertTrue(bombear(lambda: not self.janela.faixa_erro.isHidden()))
        self.assertIn("credenciais", self.janela.faixa_erro.text())
        self.assertEqual(self.janela.lista.count(), 0)

    def test_desconectar(self):
        self.conectar()
        self.janela.desconectar_selecionado()
        self.assertTrue(bombear(lambda: self.janela.lista.count() == 0))
        self.assertEqual(self.janela.pilha.currentIndex(), 0)
        self.assertTrue(self.janela.faixa_erro.isHidden())  # foi o operador: não é erro

    def test_queda_do_agente_aparece_com_o_motivo(self):
        self.conectar()
        self.server.stop()
        self.assertTrue(bombear(lambda: "conexão encerrada" in self.janela.faixa_erro.text()))
        self.assertIn("desconectado", self.janela.lista.item(0).text())
        visao = self.aba(VisaoGeral)
        self.assertFalse(visao.botao_atualizar.isEnabled())
        self.assertTrue(visao.rotulo_aviso.isHidden())

    def test_fechar_a_janela_encerra_as_conexoes(self):
        self.conectar()
        conexao = self.janela.agente_selecionado().conn
        inicio = time.monotonic()
        self.janela.close()
        self.assertLess(time.monotonic() - inicio, 5)
        self.assertFalse(conexao.connected)

    def test_a_interface_nao_trava_enquanto_conecta(self):
        with socket.socket() as mudo:  # aceita a conexão TCP e nunca responde o TLS
            mudo.bind(("127.0.0.1", 0))
            mudo.listen(1)
            inicio = time.monotonic()
            self.janela.conectar("127.0.0.1", mudo.getsockname()[1], None, SECRET)
            self.assertLess(time.monotonic() - inicio, 0.5)
        self.assertTrue(bombear(lambda: not self.janela.faixa_erro.isHidden()))


class AgentesDaConfiguracaoTests(InterfaceCase):
    config = {"agentes": ["10.0.0.1", "10.0.0.2:6000"]}

    def test_aparecem_na_lista_como_nao_conectados(self):
        textos = [self.janela.lista.item(i).text() for i in range(self.janela.lista.count())]
        self.assertEqual(len(textos), 2)
        self.assertIn("10.0.0.1:5055", textos[0])
        self.assertIn("não conectado", textos[1])


@unittest.skipIf(SEM_QT, SEM_QT or "")
class DialogoTests(unittest.TestCase):
    def test_conectar_valida_os_campos(self):
        d = DialogoConectar(None, 5055, "lab-pc:6000", "segredo-bom")
        self.addCleanup(d.deleteLater)
        self.assertEqual(d.valores(), ("lab-pc", 6000, None, "segredo-bom"))
        for campo, ruim in ((d.campo_endereco, "a b"), (d.campo_segredo, "curto")):
            anterior = campo.text()
            campo.setText(ruim)
            d.accept()
            self.assertFalse(d.rotulo_erro.isHidden())
            self.assertNotEqual(d.result(), 1)
            campo.setText(anterior)
        d.accept()
        self.assertEqual(d.result(), 1)

    def test_o_segredo_fica_escondido(self):
        d = DialogoConectar(None, 5055)
        self.addCleanup(d.deleteLater)
        self.assertEqual(d.campo_segredo.echoMode().name, "Password")

    def test_confianca_mostra_a_impressao_digital_inteira_e_o_padrao_e_recusar(self):
        d = DialogoConfianca(None, "h", 1, FINGERPRINT)
        self.addCleanup(d.deleteLater)
        self.assertEqual("".join(d.rotulo_fingerprint.text().split()), FINGERPRINT)
        from PySide6.QtWidgets import QPushButton

        padrao = [b.text() for b in d.findChildren(QPushButton) if b.isDefault()]
        self.assertEqual(padrao, ["Recusar"])

    def test_funcoes_de_formatacao(self):
        self.assertEqual(em_duas_linhas("SHA256:AB"), "SHA256:AB")
        self.assertEqual(em_duas_linhas(FINGERPRINT).count("\n"), 1)
        self.assertEqual(formatar_duracao(59), "0 min")
        self.assertEqual(formatar_duracao(3 * 3600 + 120), "3 h 2 min")
        self.assertEqual(formatar_duracao(2 * 86400 + 60), "2 d 0 h 1 min")


@unittest.skipIf(SEM_QT, SEM_QT or "")
class PerguntaDeOutraThreadTests(InterfaceCase):
    def test_confirmacao_roda_na_thread_principal(self):
        onde, saida = [], []

        def dialogo(host, porta, fp):
            onde.append(threading.current_thread() is threading.main_thread())
            return True

        t = threading.Thread(target=lambda: saida.append(self.janela.ponte.perguntar(dialogo, "h", 1, "f")))
        t.start()
        self.assertTrue(bombear(lambda: not t.is_alive()))
        self.assertEqual((onde, saida), ([True], [True]))

    def test_fechar_a_janela_responde_nao(self):
        saida = []
        t = threading.Thread(
            target=lambda: saida.append(self.janela.ponte.perguntar(lambda *a: True, "h", 1, "f"))
        )
        t.start()
        time.sleep(0.2)  # a pergunta está esperando a thread principal
        self.janela.close()
        t.join(3)
        self.assertEqual(saida, [False])


if __name__ == "__main__":
    unittest.main()
