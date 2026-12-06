"""Concorrência e robustez do agente: filas, ordem, lock de escrita, kill switch e agente
ocupado. Rodar: PYTHONPATH=src python -m unittest discover -s tests
"""

import logging
import socket
import struct
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

import psutil

from agent.command_executer_thread import FilaDeTrabalho
from agent.handlers.exec_handler import ExecHandler
from agent.handlers.files_handler import FileHandlers
from agent.server import CONEXOES_PENDENTES_MAX, AgentServer
from agent.session import AGENTE_OCUPADO
from controller.connection import EVENTO_DESCONECTADO, AgenteOcupado, Connection
from shared.config import AgentConfig, ConfigError
from shared.protocol import MAX_MESSAGE_SIZE, Acao, Status, make_command
from shared.receiver import recv_msg
from shared.sender import send_msg
from shared.auth import compute_proof
from test_input import FalsoBackend, FalsoObservador
from tls_helper import CONTEXTO, socket_tls, verificador

SECRET = "segredo-de-teste"
LOG = logging.getLogger("teste.fila")
LOG.addHandler(logging.NullHandler())
LOG.propagate = False


def esperar(condicao, timeout=5.0):
    """True assim que `condicao()` valer; False se o prazo acabar."""
    fim = time.monotonic() + timeout
    while time.monotonic() < fim:
        if condicao():
            return True
        time.sleep(0.02)
    return condicao()


class ServidorCase(unittest.TestCase):
    config: dict = {}
    observador = None
    entrada = None

    def setUp(self):
        self.server = AgentServer(
            AgentConfig(host="127.0.0.1", porta=0, **self.config),
            secret=SECRET, contexto_tls=CONTEXTO, observador=self.observador, entrada=self.entrada,
        )
        self.server.open()
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._parar)

    def _parar(self):
        self.server.stop()
        self.thread.join(5)
        self.assertFalse(self.thread.is_alive(), "serve_forever não parou")

    def conecta(self):
        conn = Connection("127.0.0.1", self.server.port, secret=SECRET, verificador=verificador())
        conn.connect()
        self.addCleanup(conn.close)
        return conn

    def resposta(self, conn, timeout=5.0):
        return conn.incoming.get(timeout=timeout)

    def tratador_preso(self, nome="PRESO"):
        """Registra um tratador que só termina quando o teste liberar. Devolve (começou, liberar)."""
        comecou, liberar = threading.Event(), threading.Event()

        def preso(msg):
            comecou.set()
            liberar.wait(10)
            return "liberado"

        self.server.handlers[nome] = preso
        self.addCleanup(liberar.set)
        return comecou, liberar


class ComandosSimultaneosTests(ServidorCase):
    def test_sysinfo_responde_antes_de_um_exec_demorado(self):
        conn = self.conecta()
        lento = conn.send(Acao.EXEC, {"cmd": f'"{sys.executable}" -c "import time; time.sleep(3)"'})
        rapido = conn.send(Acao.SYSINFO)
        primeiro = self.resposta(conn)
        segundo = self.resposta(conn, timeout=10)
        self.assertEqual((primeiro["id"], segundo["id"]), (rapido, lento))
        self.assertEqual(segundo["resultado"]["codigo"], 0)

    def test_echo_responde_mesmo_com_todos_os_workers_ocupados(self):
        comecou, _ = self.tratador_preso()
        conn = self.conecta()
        for _ in range(self.server.config.workers_sessao):
            conn.send("PRESO")
        self.assertTrue(comecou.wait(3))
        self.assertEqual(conn.request(Acao.ECHO, timeout=2)["status"], Status.OK)

    def test_respostas_concorrentes_chegam_inteiras_e_com_o_id_certo(self):
        self.server.handlers["GRANDE"] = lambda msg: msg["args"]["marca"] * msg["args"]["vezes"]
        conn = self.conecta()
        falhas = []

        def pedir(thread):
            for n in range(15):
                marca = f"<{thread}-{n}>"
                # pedidos e respostas grandes ao mesmo tempo: leitura e escrita simultâneas
                args = {"marca": marca, "vezes": 20_000, "lastro": "x" * 100_000}
                r = conn.request("GRANDE", args, timeout=30)
                if r["status"] != Status.OK or r["resultado"] != marca * 20_000:
                    falhas.append(marca)
                if conn.request(Acao.ECHO, {"m": marca}, timeout=30)["resultado"] != {"eco": {"m": marca}}:
                    falhas.append("eco " + marca)

        threads = [threading.Thread(target=pedir, args=(t,)) for t in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(60)
        self.assertFalse(any(t.is_alive() for t in threads))
        self.assertEqual(falhas, [])
        self.assertTrue(conn.connected)

    def test_resposta_grande_demais_vira_erro_e_a_sessao_continua(self):
        self.server.handlers["ENORME"] = lambda msg: "x" * (MAX_MESSAGE_SIZE + 1)
        conn = self.conecta()
        r = conn.request("ENORME", timeout=20)
        self.assertEqual(r["status"], Status.ERRO)
        self.assertIn("excede o limite", r["erro"])
        self.assertEqual(conn.request(Acao.ECHO)["status"], Status.OK)

    def test_bye_encerra_a_sessao_e_libera_o_lugar(self):
        conn = self.conecta()
        self.assertEqual(conn.request(Acao.BYE)["resultado"], {"encerrando": True})
        self.assertEqual(self.resposta(conn)["acao"], EVENTO_DESCONECTADO)
        self.assertEqual(self.conecta().request(Acao.ECHO)["status"], Status.OK)


class OrdemDaEntradaTests(ServidorCase):
    def setUp(self):
        self.be = FalsoBackend()
        self.entrada, self.observador = self.be, FalsoObservador([])
        super().setUp()

    def test_movimentos_chegam_na_ordem_em_que_foram_enviados(self):
        conn = self.conecta()
        ids = [conn.send(Acao.MOUSE_MOVE, {"x": n, "y": n}) for n in range(50)]
        respostas = [self.resposta(conn) for _ in ids]
        self.assertEqual([r["id"] for r in respostas], ids)
        self.assertEqual(self.be.chamadas, [("abs", n, n) for n in range(50)])

    def test_comando_lento_nao_segura_o_mouse(self):
        comecou, _ = self.tratador_preso()
        conn = self.conecta()
        conn.send("PRESO")
        self.assertTrue(comecou.wait(3))
        self.assertEqual(conn.request(Acao.MOUSE_MOVE, {"x": 1, "y": 2}, timeout=2)["status"], Status.OK)

    def test_kill_switch_nao_espera_a_entrada_presa(self):
        """stop() vem da thread da janela, da qual a entrada depende: não pode esperá-la."""
        comecou, liberar = threading.Event(), threading.Event()
        self.addCleanup(liberar.set)

        def mover_preso(x, y):
            comecou.set()
            liberar.wait(10)

        self.be.mover_absoluto = mover_preso
        conn = self.conecta()
        conn.send(Acao.MOUSE_MOVE, {"x": 1, "y": 1})
        self.assertTrue(comecou.wait(3))
        inicio = time.monotonic()
        self.server.stop()
        self.assertLess(time.monotonic() - inicio, 0.5)
        self.thread.join(3)  # o mesmo prazo que o agent.py dá
        self.assertFalse(self.thread.is_alive())


class FilaCheiaTests(ServidorCase):
    config = {"workers_sessao": 1, "fila_max": 1}

    def test_fila_cheia_responde_ocupado_e_o_agente_segue_atendendo(self):
        comecou, liberar = self.tratador_preso()
        conn = self.conecta()
        rodando = conn.send("PRESO")
        self.assertTrue(comecou.wait(3))
        esperando = conn.send("PRESO")
        with self.assertLogs("agente", "INFO") as logs:
            recusado = conn.send("PRESO")
            r = self.resposta(conn)
        self.assertEqual((r["id"], r["status"], r["erro"]), (recusado, Status.ERRO, AGENTE_OCUPADO))
        self.assertTrue(any(f"-> PRESO (id={recusado})" in l for l in logs.output),
                        "o comando recusado também vai para o log")
        liberar.set()
        self.assertEqual({self.resposta(conn)["id"], self.resposta(conn)["id"]}, {rodando, esperando})
        self.assertEqual(conn.request("PRESO")["status"], Status.OK)


class FimDaSessaoTests(ServidorCase):
    def setUp(self):
        self.eventos = []
        self.observador = FalsoObservador(self.eventos)
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.pasta = Path(tmp.name)

    def exec_longo(self, conn):
        """Dispara um EXEC de 60 s e devolve o processo Python que ele criou."""
        arquivo = self.pasta / "pid.txt"
        script = self.pasta / "dorme.py"
        script.write_text(
            "import os, pathlib, time\n"
            f"pathlib.Path(r'{arquivo}').write_text(str(os.getpid()))\n"
            "time.sleep(60)\n",
            encoding="utf-8",
        )
        conn.send(Acao.EXEC, {"cmd": f'"{sys.executable}" "{script}"'})
        self.assertTrue(esperar(lambda: arquivo.exists() and arquivo.read_text(), 10), "o EXEC não começou")
        processo = psutil.Process(int(arquivo.read_text()))

        def limpar():
            if processo.is_running():
                processo.kill()

        self.addCleanup(limpar)
        return processo

    def terminou(self, processo):
        try:
            return not processo.is_running() or processo.status() == psutil.STATUS_ZOMBIE
        except psutil.NoSuchProcess:  # sumiu entre uma consulta e a outra
            return True

    def test_kill_switch_mata_o_exec_em_andamento(self):
        conn = self.conecta()
        processo = self.exec_longo(conn)
        self.server.stop()
        self.assertTrue(esperar(lambda: self.terminou(processo)), "o filho do EXEC continuou vivo")
        self.thread.join(3)
        self.assertFalse(self.thread.is_alive())
        self.assertEqual(self.eventos[-1], ("encerrada",))

    def test_queda_do_controlador_mata_o_exec_e_libera_o_agente(self):
        conn = self.conecta()
        processo = self.exec_longo(conn)
        conn.close()
        self.assertTrue(esperar(lambda: self.terminou(processo)), "o filho do EXEC continuou vivo")
        outra = self.conecta()
        r = outra.request(Acao.EXEC, {"cmd": "echo de novo"})  # o EXEC voltou a ser aceito
        self.assertEqual(r["resultado"]["stdout"].strip(), "de novo")

    def test_indicador_so_e_avisado_depois_que_os_comandos_param(self):
        comecou = threading.Event()

        def demora(msg):
            comecou.set()
            time.sleep(0.4)
            self.eventos.append(("terminou",))

        self.server.handlers["DEMORA"] = demora
        conn = self.conecta()
        conn.send("DEMORA")
        self.assertTrue(comecou.wait(3))
        conn.close()
        self.assertTrue(esperar(lambda: ("encerrada",) in self.eventos))
        self.assertEqual(self.eventos[-2:], [("terminou",), ("encerrada",)])

    def test_nao_sobram_threads_da_sessao(self):
        conn = self.conecta()
        conn.request(Acao.SYSINFO)
        conn.close()
        self.assertTrue(esperar(lambda: not [
            t for t in threading.enumerate() if t.name.startswith("sessao-")
        ]))


class AgenteOcupadoTests(ServidorCase):
    def test_segundo_controlador_recebe_recusa_clara_e_depois_consegue_entrar(self):
        primeiro = self.conecta()
        with self.assertLogs("agente", "WARNING") as logs:
            with self.assertRaisesRegex(AgenteOcupado, "já atende outro controlador") as cm:
                self.conecta()
        self.assertNotIn("127.0.0.1", str(cm.exception))  # não revela quem está conectado
        self.assertTrue(any("recusada: o agente já atende 127.0.0.1" in l for l in logs.output))
        self.assertEqual(primeiro.request(Acao.ECHO)["status"], Status.OK)  # não foi afetado
        primeiro.close()
        self.assertEqual(self.conecta().request(Acao.ECHO)["status"], Status.OK)

    def test_recusado_nao_chega_a_receber_o_desafio(self):
        self.conecta()
        with socket_tls(self.server.port, timeout=5) as s:
            aviso = recv_msg(s)
        self.assertEqual((aviso["tipo"], aviso["acao"]), ("evento", Acao.BYE))


class ConexoesPendentesTests(ServidorCase):
    config = {"auth_timeout": 1.5}

    def test_excesso_de_conexoes_mudas_e_descartado_e_o_agente_se_recupera(self):
        mudas = [socket.create_connection(("127.0.0.1", self.server.port), timeout=5)
                 for _ in range(CONEXOES_PENDENTES_MAX)]
        for s in mudas:
            self.addCleanup(s.close)
        time.sleep(0.3)
        with socket.create_connection(("127.0.0.1", self.server.port), timeout=5) as demais:
            inicio = time.monotonic()
            try:
                self.assertEqual(demais.recv(1), b"")
            except ConnectionError:
                pass
            self.assertLess(time.monotonic() - inicio, 1.0, "deveria ser descartada na hora")
        for s in mudas:
            s.close()
        time.sleep(0.3)
        self.assertEqual(self.conecta().request(Acao.ECHO)["status"], Status.OK)

    def test_stop_nao_espera_o_prazo_de_quem_esta_no_handshake(self):
        muda = socket.create_connection(("127.0.0.1", self.server.port), timeout=5)
        self.addCleanup(muda.close)
        time.sleep(0.3)
        inicio = time.monotonic()
        self.server.stop()
        self.thread.join(3)
        self.assertFalse(self.thread.is_alive())
        self.assertLess(time.monotonic() - inicio, 1.4)


class RobustezTests(ServidorCase):
    def autenticado(self):
        s = socket_tls(self.server.port)
        self.addCleanup(s.close)
        desafio = recv_msg(s)
        send_msg(s, make_command(Acao.AUTH, {"prova": compute_proof(SECRET, desafio["args"]["nonce"])}))
        self.assertEqual(recv_msg(s)["status"], Status.OK)
        return s

    def derrubado_e_agente_de_pe(self, quadro):
        s = self.autenticado()
        s.sendall(quadro)
        try:
            self.assertIsNone(recv_msg(s))
        except ConnectionError:
            pass
        s.close()
        self.assertEqual(self.conecta().request(Acao.ECHO)["status"], Status.OK)

    def test_json_invalido(self):
        self.derrubado_e_agente_de_pe(struct.pack("!I", 7) + b"{quebra")

    def test_quadro_gigante(self):
        self.derrubado_e_agente_de_pe(struct.pack("!I", MAX_MESSAGE_SIZE + 1))

    def test_envelope_incompleto(self):
        corpo = b'{"id": "a"}'
        self.derrubado_e_agente_de_pe(struct.pack("!I", len(corpo)) + corpo)


class PutSimultaneoTests(unittest.TestCase):
    def test_segundo_put_no_mesmo_destino_e_recusado(self):
        with tempfile.TemporaryDirectory() as pasta:
            h = FileHandlers(pasta, 100)
            destino = Path(pasta).resolve() / "a.bin"
            pedido = make_command(Acao.PUT, {"caminho": "a.bin", "dados": "b2k=", "final": False})
            with h._reservar(destino):
                with self.assertRaisesRegex(ValueError, "em andamento"):
                    h.put(pedido)
                h.put(make_command(Acao.PUT, {"caminho": "b.bin", "dados": "b2k=", "final": False}))
            self.assertEqual(h.put(pedido), {"recebido": 2})  # liberado, volta a aceitar


class ExecInterrompidoTests(unittest.TestCase):
    def test_depois_de_interromper_nada_novo_roda_ate_abrir_de_novo(self):
        h = ExecHandler.de_config(AgentConfig())
        pedido = make_command(Acao.EXEC, {"cmd": f'"{sys.executable}" -c "import time; time.sleep(30)"'})
        h.interromper()
        inicio = time.monotonic()
        self.assertNotEqual(h.handle(pedido)["codigo"], 0)
        self.assertLess(time.monotonic() - inicio, 10)
        h.abrir()
        self.assertEqual(h.handle(make_command(Acao.EXEC, {"cmd": "echo ok"}))["codigo"], 0)


class FilaDeTrabalhoTests(unittest.TestCase):
    def fila(self, workers=1, capacidade=10):
        fila = FilaDeTrabalho("teste", workers, capacidade, LOG)
        fila.iniciar()
        self.addCleanup(fila.parar, 1.0)
        return fila

    def test_um_worker_preserva_a_ordem(self):
        fila, feitos = self.fila(capacidade=200), []
        for n in range(100):
            self.assertTrue(fila.enfileirar(lambda n=n: feitos.append(n)))
        self.assertTrue(esperar(lambda: len(feitos) == 100))
        self.assertEqual(feitos, list(range(100)))

    def test_tarefa_com_erro_nao_derruba_o_worker(self):
        fila, ok = self.fila(), threading.Event()
        fila.enfileirar(lambda: 1 / 0)
        fila.enfileirar(ok.set)
        self.assertTrue(ok.wait(3))

    def test_cheia_recusa_sem_bloquear(self):
        fila, liberar, comecou = self.fila(capacidade=1), threading.Event(), threading.Event()
        self.addCleanup(liberar.set)
        fila.enfileirar(lambda: (comecou.set(), liberar.wait(5)))
        self.assertTrue(comecou.wait(3))
        self.assertTrue(fila.enfileirar(lambda: None))
        self.assertFalse(fila.enfileirar(lambda: None))

    def test_parar_descarta_as_pendentes_e_nao_aceita_mais(self):
        fila, liberar, comecou, rodou = self.fila(), threading.Event(), threading.Event(), []
        fila.enfileirar(lambda: (comecou.set(), liberar.wait(5)))
        self.assertTrue(comecou.wait(3))
        fila.enfileirar(lambda: rodou.append(1))
        threading.Timer(0.1, liberar.set).start()
        self.assertTrue(fila.parar(3))
        self.assertEqual(rodou, [])
        self.assertFalse(fila.enfileirar(lambda: None))

    def test_parar_desiste_no_prazo_se_uma_tarefa_prende(self):
        fila, liberar, comecou = self.fila(workers=2, capacidade=1), threading.Event(), threading.Event()
        self.addCleanup(liberar.set)
        fila.enfileirar(lambda: (comecou.set(), liberar.wait(10)))
        self.assertTrue(comecou.wait(3))
        inicio = time.monotonic()
        self.assertFalse(fila.parar(0.3))
        self.assertLess(time.monotonic() - inicio, 1.5)

    def test_limites_da_configuracao(self):
        self.assertEqual((AgentConfig().workers_sessao, AgentConfig().fila_max), (4, 64))
        for campo, ruim in (("workers_sessao", 0), ("workers_sessao", 17), ("fila_max", 0), ("fila_max", 1025)):
            with self.assertRaisesRegex(ConfigError, campo):
                AgentConfig(**{campo: ruim})


class PortaOcupadaTests(unittest.TestCase):
    def test_segundo_agente_na_mesma_porta_e_recusado(self):
        primeiro = AgentServer(AgentConfig(host="127.0.0.1", porta=0), secret=SECRET, contexto_tls=CONTEXTO)
        primeiro.open()
        self.addCleanup(primeiro.stop)
        segundo = AgentServer(
            AgentConfig(host="127.0.0.1", porta=primeiro.port), secret=SECRET, contexto_tls=CONTEXTO
        )
        self.addCleanup(segundo.stop)
        with self.assertRaises(OSError):
            segundo.open()


if __name__ == "__main__":
    unittest.main()
