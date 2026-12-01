"""PS e KILL (RF11). Os testes só encerram processos filhos criados por eles mesmos; nos casos
de recusa, terminate/kill são substituídos por falsos, para um defeito na proteção não derrubar
o próprio terminal de quem roda a suíte. Rodar: PYTHONPATH=src python -m unittest discover -s tests
"""

import contextlib
import os
import subprocess
import sys
import threading
import unittest
from unittest import mock

import psutil

from agent.handlers.process_handler import LIMITE_MAX, PID_MAX, ProcessHandlers
from agent.server import AgentServer
from controller.connection import Connection
from controller.controller import AJUDA, _confirmar_no_terminal, executar, formatar_ps
from controller.transfer import TransferError
from shared.config import AgentConfig
from shared.protocol import Acao, make_command, make_response
from tls_helper import CONTEXTO, verificador

SECRET = "segredo-de-teste"
CAMPOS = {"pid", "ppid", "nome", "usuario", "cpu_percentual", "memoria_rss", "estado", "criado_em"}


def msg(acao, **args):
    return make_command(acao, args)


@contextlib.contextmanager
def sinais_falsos():
    """Troca terminate e kill do psutil por falsos: nenhum processo é encerrado de verdade."""
    with mock.patch.object(psutil.Process, "terminate") as terminate, \
            mock.patch.object(psutil.Process, "kill") as kill:
        yield terminate, kill


class ProcessoCase(unittest.TestCase):
    def setUp(self):
        self.h = ProcessHandlers(intervalo_cpu=0.05)

    def filho(self):
        """Um processo filho que dorme; é morto no fim do teste se ainda estiver vivo."""
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])

        def limpar():
            if p.poll() is None:
                p.kill()
            p.wait(timeout=10)

        self.addCleanup(limpar)
        return p

    def ps(self, **args):
        return self.h.ps(msg(Acao.PS, **args))

    def kill(self, **args):
        return self.h.kill(msg(Acao.KILL, **args))


class PsTests(ProcessoCase):
    def test_lista_inclui_o_proprio_processo_com_todos_os_campos(self):
        r = self.ps(limite=LIMITE_MAX)
        self.assertEqual(r["pid_agente"], os.getpid())
        self.assertEqual(r["total"], len(r["processos"]))
        self.assertFalse(r["truncado"])
        eu = next(p for p in r["processos"] if p["pid"] == os.getpid())
        self.assertEqual(set(eu), CAMPOS)
        self.assertGreater(eu["memoria_rss"], 0)
        self.assertEqual(eu["ppid"], os.getppid())
        self.assertRegex(eu["criado_em"], r"^\d{4}-\d\d-\d\dT")
        if os.name == "nt":  # no Windows o estado não é consultado (ver _descrever)
            self.assertIsNone(eu["estado"])
        else:
            self.assertIsNotNone(eu["estado"])

    def test_ordena_por_uso_de_cpu_decrescente(self):
        usos = [p["cpu_percentual"] or 0.0 for p in self.ps()["processos"]]
        self.assertEqual(usos, sorted(usos, reverse=True))

    def test_filtro_por_nome_ignora_maiusculas(self):
        nome = psutil.Process().name()
        r = self.ps(filtro=nome.upper(), limite=LIMITE_MAX)
        self.assertIn(os.getpid(), [p["pid"] for p in r["processos"]])
        for p in r["processos"]:
            self.assertIn(nome.lower(), f"{p['nome']} {p['usuario']}".lower())

    def test_filtro_por_usuario(self):
        usuario = psutil.Process().username()
        r = self.ps(filtro=usuario.upper(), limite=LIMITE_MAX)
        self.assertIn(os.getpid(), [p["pid"] for p in r["processos"]])

    def test_filtro_sem_resultado(self):
        r = self.ps(filtro="nao-existe-processo-com-este-nome-xyz")
        self.assertEqual((r["processos"], r["total"], r["truncado"]), ([], 0, False))

    def test_limite_corta_a_lista_e_marca_truncado(self):
        r = self.ps(limite=1)
        self.assertEqual(len(r["processos"]), 1)
        self.assertGreater(r["total"], 1)
        self.assertTrue(r["truncado"])

    def test_argumentos_invalidos(self):
        for ruim in ("10", 0, -1, LIMITE_MAX + 1, True, 1.5, None):
            with self.assertRaisesRegex(ValueError, "limite", msg=repr(ruim)):
                self.ps(limite=ruim)
        for ruim in (123, None, ["a"]):
            with self.assertRaisesRegex(ValueError, "filtro", msg=repr(ruim)):
                self.ps(filtro=ruim)

    def test_acesso_negado_vira_null_e_processo_que_sumiu_e_ignorado(self):
        class Protegido:
            """Processo que deixa ver o PID e o nome, mas nega o resto."""
            pid = 111

            def oneshot(self):
                return contextlib.nullcontext()

            def name(self):
                return "protegido"

            def __getattr__(self, atributo):
                def negar(*args):
                    raise psutil.AccessDenied(self.pid)
                return negar

        class Sumiu(Protegido):
            pid = 222

            def name(self):
                raise psutil.NoSuchProcess(self.pid)

        with mock.patch("psutil.process_iter", return_value=[Protegido(), Sumiu()]):
            r = self.ps()
        self.assertEqual([p["pid"] for p in r["processos"]], [111])
        p = r["processos"][0]
        self.assertEqual(p["nome"], "protegido")
        for campo in CAMPOS - {"pid", "nome"}:
            self.assertIsNone(p[campo], campo)

    @unittest.skipUnless(os.name == "nt", "o PID 0 ocioso é do Windows")
    def test_windows_omite_o_processo_ocioso(self):
        self.assertNotIn(0, [p["pid"] for p in self.ps(limite=LIMITE_MAX)["processos"]])


class KillTests(ProcessoCase):
    def test_encerra_um_processo_filho(self):
        p = self.filho()
        r = self.kill(pid=p.pid)
        self.assertEqual((r["pid"], r["encerrado"], r["forcado"]), (p.pid, True, False))
        self.assertIn("python", r["nome"].lower())
        p.wait(timeout=5)

    def test_forcar_tambem_encerra(self):
        p = self.filho()
        r = self.kill(pid=p.pid, forcar=True)
        self.assertEqual((r["encerrado"], r["forcado"]), (True, True))
        p.wait(timeout=5)

    def test_registra_no_log_o_nome_do_processo(self):
        p = self.filho()
        with self.assertLogs("agente.processos", "INFO") as logs:
            self.kill(pid=p.pid)
        self.assertIn(str(p.pid), logs.output[0])
        self.assertIn("python", logs.output[0].lower())

    def test_recusa_o_agente_e_os_ancestrais(self):
        agente = psutil.Process()
        protegidos = [agente.pid, *(a.pid for a in agente.parents())]
        self.assertIn(os.getppid(), protegidos)
        with sinais_falsos() as (terminate, kill):
            for pid in protegidos:
                if pid in (0, 1, 4):
                    continue  # cobertos pelo teste dos processos de sistema
                for forcar in (False, True):
                    with self.assertRaisesRegex(ValueError, "kill switch", msg=str(pid)):
                        self.kill(pid=pid, forcar=forcar)
        terminate.assert_not_called()
        kill.assert_not_called()

    def test_recusa_processos_do_sistema(self):
        with sinais_falsos() as (terminate, kill):
            for pid in (1, 4):
                with self.assertRaisesRegex(ValueError, "processo do sistema"):
                    self.kill(pid=pid, forcar=True)
            with self.assertRaisesRegex(ValueError, "pid"):
                self.kill(pid=0)
        terminate.assert_not_called()
        kill.assert_not_called()

    def test_recusa_pid_inexistente(self):
        pid = PID_MAX
        while psutil.pid_exists(pid):
            pid -= 1
        with sinais_falsos(), self.assertRaisesRegex(ValueError, "não existe processo"):
            self.kill(pid=pid)

    def test_recusa_argumentos_invalidos(self):
        with sinais_falsos() as (terminate, kill):
            for ruim in (True, "123", 1.5, -5, PID_MAX + 1, None):
                with self.assertRaisesRegex(ValueError, "pid", msg=repr(ruim)):
                    self.kill(pid=ruim)
            with self.assertRaisesRegex(ValueError, "pid"):
                self.kill()
            for ruim in ("sim", 1, None):
                with self.assertRaisesRegex(ValueError, "forcar", msg=repr(ruim)):
                    self.kill(pid=os.getpid(), forcar=ruim)
        terminate.assert_not_called()
        kill.assert_not_called()

    def test_sem_permissao_vira_erro_claro(self):
        p = self.filho()
        with mock.patch.object(psutil.Process, "terminate", side_effect=psutil.AccessDenied(p.pid)):
            with self.assertRaisesRegex(ValueError, f"sem permissão para encerrar o PID {p.pid}"):
                self.kill(pid=p.pid)
        self.assertIsNone(p.poll(), "o processo não deveria ter sido encerrado")

    def test_processo_que_nao_sai_no_prazo(self):
        p = self.filho()
        h = ProcessHandlers(espera=0.2)
        with sinais_falsos() as (terminate, _):  # o pedido é "ignorado" pelo processo
            r = h.kill(msg(Acao.KILL, pid=p.pid))
        terminate.assert_called_once()
        self.assertEqual((r["encerrado"], r["forcado"]), (False, False))
        self.assertIsNone(p.poll())


def _processo(pid, nome="notepad.exe", **campos):
    base = {
        "pid": pid, "ppid": 1, "nome": nome, "usuario": "ana", "cpu_percentual": 2.5,
        "memoria_rss": 2048, "estado": "running", "criado_em": "2026-11-29T10:00:00+00:00",
    }
    return {**base, **campos}


class FalsaConexao:
    """Responde PS e KILL sem rede e guarda o que foi pedido."""

    def __init__(self, processos, encerrado=True, truncado=False):
        self.processos, self.encerrado, self.truncado = processos, encerrado, truncado
        self.pedidos = []

    def request(self, acao, args=None, timeout=None):
        args = args or {}
        self.pedidos.append((acao, args))
        if acao == Acao.PS:
            r = {"processos": self.processos, "total": len(self.processos),
                 "truncado": self.truncado, "pid_agente": 10}
        else:
            r = {"pid": args["pid"], "nome": "notepad.exe", "encerrado": self.encerrado,
                 "forcado": args["forcar"]}
        return make_response(make_command(acao, args), r)

    def acoes(self):
        return [a for a, _ in self.pedidos]


class FormatarPsTests(unittest.TestCase):
    def test_marca_o_agente_e_mostra_interrogacao_no_que_falta(self):
        texto = formatar_ps({
            "processos": [
                _processo(10, "python.exe"),
                _processo(20, None, usuario=None, cpu_percentual=None, memoria_rss=None),
            ],
            "total": 2, "truncado": False, "pid_agente": 10,
        })
        linhas = texto.splitlines()
        self.assertIn("PID", linhas[0])
        self.assertTrue(linhas[1].startswith("*"))
        self.assertIn("python.exe", linhas[1])
        self.assertIn("2.0 KB", linhas[1])
        self.assertFalse(linhas[2].startswith("*"))
        self.assertEqual(linhas[2].count("?"), 4)
        self.assertIn("2 processo(s)", linhas[-1])

    def test_avisa_quando_a_lista_foi_cortada(self):
        texto = formatar_ps({"processos": [_processo(1)], "total": 9, "truncado": True, "pid_agente": 10})
        self.assertIn("mostrando 1 de 9", texto)

    def test_lista_vazia(self):
        vazio = {"processos": [], "total": 0, "truncado": False, "pid_agente": 10}
        self.assertEqual(formatar_ps(vazio), "nenhum processo encontrado")


class CliTests(unittest.TestCase):
    def setUp(self):
        self.conn = FalsaConexao([_processo(1234)])
        self.perguntas = []

    def sim(self, pergunta):
        self.perguntas.append(pergunta)
        return True

    def test_ajuda_lista_os_comandos(self):
        self.assertIn("ps [filtro]", AJUDA)
        self.assertIn("kill <pid> [forcar]", AJUDA)

    def test_ps_com_e_sem_filtro(self):
        self.assertIn("notepad.exe", executar(self.conn, "ps"))
        executar(self.conn, "ps  note pad ")
        self.assertEqual(self.conn.pedidos, [(Acao.PS, {}), (Acao.PS, {"filtro": "note pad"})])

    def test_kill_confirmado_mostra_o_nome_e_envia(self):
        saida = executar(self.conn, "kill 1234", confirmar=self.sim)
        self.assertEqual(self.perguntas, ["Encerrar PID 1234 (notepad.exe)?"])
        self.assertEqual(self.conn.pedidos[-1], (Acao.KILL, {"pid": 1234, "forcar": False}))
        self.assertEqual(saida, "PID 1234 (notepad.exe) encerrado")

    def test_kill_forcar(self):
        for palavra in ("forcar", "forçar", "FORCAR"):
            saida = executar(self.conn, f"kill 1234 {palavra}", confirmar=self.sim)
            self.assertEqual(self.conn.pedidos[-1], (Acao.KILL, {"pid": 1234, "forcar": True}))
            self.assertIn("à força", saida)

    def test_kill_recusado_nao_envia(self):
        saida = executar(self.conn, "kill 1234", confirmar=lambda _: False)
        self.assertIn("cancelado", saida)
        self.assertNotIn(Acao.KILL, self.conn.acoes())

    def test_kill_sem_como_confirmar_nao_envia(self):
        self.assertIn("cancelado", executar(self.conn, "kill 1234"))
        self.assertNotIn(Acao.KILL, self.conn.acoes())

    def test_kill_de_pid_que_nao_esta_na_lista(self):
        self.assertIn("nenhum processo", executar(self.conn, "kill 999", confirmar=self.sim))
        self.assertEqual((self.perguntas, self.conn.acoes()), ([], [Acao.PS]))

    def test_kill_com_lista_cortada_ainda_pergunta(self):
        conn = FalsaConexao([_processo(1)], truncado=True)
        executar(conn, "kill 999", confirmar=self.sim)
        self.assertEqual(self.perguntas, ["Encerrar PID 999 (nome desconhecido)?"])

    def test_kill_que_nao_terminou_sugere_forcar(self):
        conn = FalsaConexao([_processo(1234)], encerrado=False)
        self.assertIn("tente: kill 1234 forcar", executar(conn, "kill 1234", confirmar=self.sim))
        self.assertNotIn("tente", executar(conn, "kill 1234 forcar", confirmar=self.sim))

    def test_kill_com_argumentos_errados_mostra_o_uso(self):
        for linha in ("kill", "kill abc", "kill 1.5", "kill 12 agora", "kill 1 forcar x"):
            self.assertIn("uso:", executar(self.conn, linha, confirmar=self.sim), linha)
        self.assertEqual(self.conn.pedidos, [])

    def test_confirmacao_no_terminal_so_aceita_s_ou_sim(self):
        for resposta, esperado in (("s", True), (" SIM ", True), ("", False), ("n", False), ("y", False)):
            with mock.patch("builtins.input", return_value=resposta):
                self.assertEqual(_confirmar_no_terminal("?"), esperado, resposta)
        with mock.patch("builtins.input", side_effect=EOFError):
            self.assertFalse(_confirmar_no_terminal("?"))


class ViaRedeTests(ProcessoCase):
    def setUp(self):
        super().setUp()
        servidor = AgentServer(AgentConfig(host="127.0.0.1", porta=0), secret=SECRET, contexto_tls=CONTEXTO)
        servidor.open()
        thread = threading.Thread(target=servidor.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 3)
        self.addCleanup(servidor.stop)
        self.conn = Connection("127.0.0.1", servidor.port, secret=SECRET, verificador=verificador())
        self.conn.connect()
        self.addCleanup(self.conn.close)

    def test_ps_e_kill_de_ponta_a_ponta(self):
        p = self.filho()
        lista = executar(self.conn, "ps python")
        self.assertIn(str(p.pid), lista)
        self.assertRegex(lista, rf"(?m)^\*\s+{os.getpid()}\s")
        self.assertIn("encerrado", executar(self.conn, f"kill {p.pid}", confirmar=lambda _: True))
        p.wait(timeout=5)

    def test_recusa_do_agente_chega_ao_controlador_e_a_sessao_continua(self):
        with sinais_falsos() as (terminate, kill):
            with self.assertRaisesRegex(TransferError, "kill switch"):
                executar(self.conn, f"kill {os.getpid()}", confirmar=lambda _: True)
        terminate.assert_not_called()
        kill.assert_not_called()
        self.assertEqual(self.conn.request(Acao.ECHO)["status"], "ok")


if __name__ == "__main__":
    unittest.main()
