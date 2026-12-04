"""Abas Terminal, Arquivos e Processos da interface, com o Qt sem tela e um agente de verdade.
Rodar: PYTHONPATH=src python -m unittest discover -s tests
"""

import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

import psutil

from test_interface import SEM_QT, InterfaceCase, app, bombear

if not SEM_QT:
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtGui import QKeyEvent

    from controller.ui.abas.arquivos import Arquivos, juntar_caminho
    from controller.ui.abas.processos import Processos, filtrar_processos
    from controller.ui.abas.terminal import Terminal


class TerminalTests(InterfaceCase):
    def setUp(self):
        super().setUp()
        self.conectar()
        self.aba_terminal = self.aba(Terminal)

    def enviar(self, comando):
        self.aba_terminal.campo.setText(comando)
        self.aba_terminal.executar_comando()

    def saida(self):
        return self.aba_terminal.saida.toPlainText()

    def tecla(self, tecla):
        evento = QKeyEvent(QEvent.Type.KeyPress, tecla, Qt.KeyboardModifier.NoModifier)
        app.sendEvent(self.aba_terminal.campo, evento)
        return self.aba_terminal.campo.text()

    def test_executa_e_mostra_a_saida(self):
        self.enviar("echo ola-interface")
        self.assertEqual(self.aba_terminal.campo.text(), "")
        self.assertTrue(bombear(lambda: "código de saída: 0" in self.saida()))
        self.assertIn("> echo ola-interface", self.saida())

    def test_comando_demorado_nao_trava_a_interface_nem_os_outros(self):
        inicio = time.monotonic()
        self.enviar(f'"{sys.executable}" -c "import time; time.sleep(3); print(999)"')
        self.assertLess(time.monotonic() - inicio, 0.3)
        self.assertIn("executando 1", self.aba_terminal.rotulo_andamento.text())
        self.enviar("echo rapido")
        self.assertTrue(bombear(lambda: self.saida().count("código de saída") == 1, 2.5))
        self.assertNotIn("\n999", self.saida())
        self.assertTrue(bombear(lambda: "\n999" in self.saida()))
        self.assertEqual(self.aba_terminal.rotulo_andamento.text(), "")

    def test_historico_com_as_setas(self):
        self.enviar("echo um")
        self.enviar("echo dois")
        self.assertEqual(self.tecla(Qt.Key.Key_Up), "echo dois")
        self.assertEqual(self.tecla(Qt.Key.Key_Up), "echo um")
        self.assertEqual(self.tecla(Qt.Key.Key_Up), "echo um")
        self.assertEqual(self.tecla(Qt.Key.Key_Down), "echo dois")
        self.assertEqual(self.tecla(Qt.Key.Key_Down), "")

    def test_erro_do_agente_aparece_na_saida(self):
        del self.server.handlers["EXEC"]
        self.enviar("echo x")
        self.assertTrue(bombear(lambda: "erro: ação desconhecida" in self.saida()))


class ArquivosTests(InterfaceCase):
    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.remoto = Path(tmp.name).resolve() / "agente"
        self.local = Path(tmp.name).resolve() / "operador"
        (self.remoto / "sub").mkdir(parents=True)
        self.local.mkdir()
        (self.remoto / "dados.bin").write_bytes(os.urandom(200_000))
        self.conectar()
        self.arquivos = self.aba(Arquivos)
        self.arquivos.listar(str(self.remoto))
        self.assertTrue(bombear(lambda: "dados.bin" in self.nomes()))

    def nomes(self):
        t = self.arquivos.tabela
        return [t.item(i, 0).text() for i in range(t.rowCount())]

    def textos_das_transferencias(self):
        layout = self.arquivos.transferencias
        itens = (layout.itemAt(i).widget() for i in range(layout.count()))
        return " | ".join(w.text() for w in itens if hasattr(w, "text") and w.text())

    def test_navega_entre_pastas(self):
        self.assertEqual(self.nomes(), ["sub/", "dados.bin"])
        self.arquivos.abrir(0)
        self.assertTrue(bombear(lambda: self.arquivos.campo_caminho.text() == str(self.remoto / "sub")))
        self.arquivos.subir()
        self.assertTrue(bombear(lambda: "dados.bin" in self.nomes()))

    def test_baixa_com_sha256_conferido(self):
        destino = self.local / "copia.bin"
        self.arquivos.escolher_destino = lambda nome: str(destino)
        self.arquivos.tabela.selectRow(1)
        self.arquivos.baixar()
        self.assertTrue(bombear(lambda: "SHA-256 conferido" in self.textos_das_transferencias()))
        self.assertEqual(destino.read_bytes(), (self.remoto / "dados.bin").read_bytes())

    def test_envia_e_atualiza_a_listagem(self):
        origem = self.local / "novo.txt"
        origem.write_text("conteudo")
        self.arquivos.escolher_origem = lambda: str(origem)
        self.arquivos.enviar()
        self.assertTrue(bombear(lambda: "novo.txt" in self.nomes()))
        self.assertEqual((self.remoto / "novo.txt").read_text(), "conteudo")
        self.assertEqual(self.confirmacoes, [])

    def test_so_sobrescreve_com_confirmacao(self):
        origem = self.local / "dados.bin"
        origem.write_bytes(b"outro")
        self.arquivos.escolher_origem = lambda: str(origem)
        self.resposta_confirmacao = False
        self.arquivos.enviar()
        bombear(timeout=0.3)
        self.assertEqual((self.remoto / "dados.bin").stat().st_size, 200_000)
        self.resposta_confirmacao = True
        self.arquivos.enviar()
        # espera o aviso de fim: no Windows, ler o destino durante a troca do arquivo a impede
        self.assertTrue(bombear(lambda: "SHA-256 conferido" in self.textos_das_transferencias()))
        self.assertEqual((self.remoto / "dados.bin").read_bytes(), b"outro")
        self.assertIn("dados.bin já existe", self.confirmacoes[0][1])

    def test_baixar_sem_selecionar_arquivo(self):
        self.arquivos.tabela.selectRow(0)  # uma pasta
        self.arquivos.baixar()
        self.assertIn("Selecione um arquivo", self.janela.faixa_erro.text())


class ProcessosTests(InterfaceCase):
    def setUp(self):
        super().setUp()
        self.filho = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])

        def limpar():
            if self.filho.poll() is None:
                self.filho.kill()
            self.filho.wait(timeout=10)

        self.addCleanup(limpar)
        self.conectar()
        self.processos = self.aba(Processos)
        self.processos.atualizar()
        self.assertTrue(bombear(lambda: self.processos.tabela.rowCount() > 0, 20))

    def test_encerra_depois_da_confirmacao(self):
        self.assertFalse(self.processos.botao_encerrar.isEnabled())
        self.assertTrue(self.processos.selecionar_pid(self.filho.pid))
        self.resposta_confirmacao = False
        self.processos.encerrar()
        bombear(timeout=0.3)
        self.assertIsNone(self.filho.poll())
        self.resposta_confirmacao = True
        self.processos.encerrar()
        self.assertTrue(bombear(lambda: self.filho.poll() is not None))
        titulo, pergunta = self.confirmacoes[-1]
        self.assertEqual(titulo, "Encerrar")
        self.assertIn(f"PID {self.filho.pid}", pergunta)
        self.assertIn("em lab?", pergunta)
        self.assertTrue(bombear(lambda: not psutil.pid_exists(self.filho.pid)))

    def test_nao_deixa_encerrar_o_proprio_agente(self):
        self.assertTrue(self.processos.selecionar_pid(os.getpid()))
        self.assertFalse(self.processos.botao_encerrar.isEnabled())
        self.processos.encerrar()
        self.assertEqual(self.confirmacoes, [])

    def test_filtro_por_pid_nao_pede_nada_ao_agente(self):
        self.processos.campo_filtro.setText(str(self.filho.pid))
        self.assertEqual(self.processos.tabela.rowCount(), 1)
        self.assertIn("1 de ", self.processos.rotulo_resumo.text())


@unittest.skipIf(SEM_QT, SEM_QT or "")
class FuncoesTests(unittest.TestCase):
    def test_juntar_caminho_segue_o_sistema_do_agente(self):
        self.assertEqual(juntar_caminho("C:\\Users\\ana", "a.txt"), "C:\\Users\\ana\\a.txt")
        self.assertEqual(juntar_caminho("C:\\", "a"), "C:\\a")
        self.assertEqual(juntar_caminho("/home/ana", "a"), "/home/ana/a")
        self.assertEqual(juntar_caminho("/", "etc"), "/etc")
        self.assertEqual(juntar_caminho("/tmp/com\\barra", "a"), "/tmp/com\\barra/a")

    def test_filtrar_processos(self):
        lista = [
            {"pid": 12, "nome": "Notepad.exe", "usuario": "PC\\ana"},
            {"pid": 120, "nome": None, "usuario": None},
        ]
        self.assertEqual(filtrar_processos(lista, ""), lista)
        self.assertEqual(filtrar_processos(lista, "note"), lista[:1])
        self.assertEqual(filtrar_processos(lista, "ANA"), lista[:1])
        self.assertEqual(filtrar_processos(lista, "120"), lista[1:])
        self.assertEqual(filtrar_processos(lista, "zzz"), [])


if __name__ == "__main__":
    unittest.main()
