"""Vários agentes (RF12): Gerenciador e comandos da CLI, com agentes reais em portas livres.
Rodar: PYTHONPATH=src python -m unittest discover -s tests
"""

import json
import logging
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from agent.server import AgentServer
from controller.confianca import IdentidadeRecusada
from controller.connection import EVENTO_DESCONECTADO
from controller.controller import AJUDA, Console, _conectar_inicial, _config_da_linha_de_comando
from controller.gerenciador import CONECTADO, DESCONECTADO, Gerenciador
from shared.config import AgentConfig, ConfigError, ControllerConfig, separar_endereco
from shared.protocol import Acao, Status
from tls_helper import CONTEXTO, verificador

SECRET = "segredo-de-teste"
HOSTNAME = "-".join(socket.gethostname().split())
SILENCIOSO = logging.getLogger("teste.controlador")
SILENCIOSO.addHandler(logging.NullHandler())
SILENCIOSO.propagate = False


def esperar(condicao, timeout=5.0):
    fim = time.monotonic() + timeout
    while time.monotonic() < fim:
        if condicao():
            return True
        time.sleep(0.02)
    return condicao()


def porta_fechada():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class AgentesCase(unittest.TestCase):
    """Dois agentes de verdade (A e B) e um gerenciador."""

    def setUp(self):
        self.servidores = {}
        self.a = self.agente("A")
        self.b = self.agente("B")
        self.ger = Gerenciador(secret=SECRET, verificador=verificador(), log=SILENCIOSO)
        self.addCleanup(self.ger.fechar)

    def agente(self, marca):
        """Sobe um agente e devolve a porta. O tratador QUEM diz qual deles respondeu."""
        servidor = AgentServer(AgentConfig(host="127.0.0.1", porta=0), secret=SECRET, contexto_tls=CONTEXTO)
        servidor.handlers["QUEM"] = lambda msg: marca
        servidor.open()
        thread = threading.Thread(target=servidor.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(servidor.stop)
        self.servidores[servidor.port] = servidor
        return servidor.port

    def conecta(self, porta, nome=None):
        return self.ger.conectar("127.0.0.1", porta, nome)

    def nomes(self):
        return [a.nome for a in self.ger.agentes()]

    def quem(self, nome):
        return self.ger.obter(nome).conn.request("QUEM")["resultado"]

    def evento(self, timeout=5):
        return self.ger.eventos.get(timeout=timeout)


class ConexaoTests(AgentesCase):
    def test_dois_agentes_cada_pedido_chega_no_certo(self):
        primeiro, segundo = self.conecta(self.a), self.conecta(self.b)
        self.assertEqual(self.nomes(), [primeiro.nome, segundo.nome])
        self.assertEqual((self.quem(primeiro.nome), self.quem(segundo.nome)), ("A", "B"))
        for agente in self.ger.agentes():
            self.assertEqual(agente.estado, CONECTADO)
            self.assertIsNotNone(agente.conectado_em)

    def test_nome_padrao_e_o_hostname_e_repetido_ganha_sufixo(self):
        self.conecta(self.a)
        self.conecta(self.b)
        self.assertEqual(self.nomes(), [HOSTNAME, f"{HOSTNAME}-2"])

    def test_nome_escolhido_e_repetido(self):
        self.conecta(self.a, "lab")
        self.assertEqual(self.conecta(self.b, "lab").nome, "lab-2")

    def test_sem_sysinfo_o_nome_e_o_endereco(self):
        del self.servidores[self.a].handlers[Acao.SYSINFO]
        self.assertEqual(self.conecta(self.a).nome, f"127.0.0.1:{self.a}")

    def test_nome_invalido(self):
        for ruim in ("", "com espaco"):
            with self.assertRaisesRegex(ValueError, "nome"):
                self.conecta(self.a, ruim)
        self.assertEqual(self.nomes(), [])

    def test_mesmo_endereco_duas_vezes_e_recusado(self):
        self.conecta(self.a, "um")
        with self.assertRaisesRegex(ValueError, "já há uma conexão"):
            self.conecta(self.a, "outro")
        self.assertEqual(self.nomes(), ["um"])

    def test_falha_de_conexao_nao_entra_na_lista_e_permite_tentar_de_novo(self):
        porta = porta_fechada()
        for _ in range(2):
            with self.assertRaises(OSError):
                self.conecta(porta)
        self.assertEqual(self.nomes(), [])

    def test_identidade_recusada_chega_a_quem_pediu(self):
        class Nunca:
            def verificar(self, host, porta, fingerprint):
                raise IdentidadeRecusada("não confio")

        ger = Gerenciador(secret=SECRET, verificador=Nunca(), log=SILENCIOSO)
        self.addCleanup(ger.fechar)
        with self.assertRaises(IdentidadeRecusada):
            ger.conectar("127.0.0.1", self.a)

    def test_verifica_uma_identidade_por_vez(self):
        dentro, simultaneas, real = [0], [], verificador()

        class Lento:
            def verificar(self, host, porta, fingerprint):
                dentro[0] += 1
                simultaneas.append(dentro[0])
                time.sleep(0.2)
                dentro[0] -= 1
                real.verificar(host, porta, fingerprint)

        ger = Gerenciador(secret=SECRET, verificador=Lento(), log=SILENCIOSO)
        self.addCleanup(ger.fechar)
        threads = [threading.Thread(target=ger.conectar, args=("127.0.0.1", p)) for p in (self.a, self.b)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10)
        self.assertEqual(simultaneas, [1, 1])
        self.assertEqual(len(ger.agentes()), 2)

    def test_agentes_devolve_copias(self):
        self.conecta(self.a, "um")
        self.ger.agentes()[0].estado = "adulterado"
        self.assertEqual(self.ger.obter("um").estado, CONECTADO)

    def test_nome_inexistente(self):
        self.conecta(self.a, "um")
        for metodo in (self.ger.obter, self.ger.desconectar):
            with self.assertRaisesRegex(ValueError, "não há agente chamado 'x' .*um"):
                metodo("x")


class DesconexaoTests(AgentesCase):
    def test_queda_de_um_nao_afeta_o_outro(self):
        self.conecta(self.a, "um")
        self.conecta(self.b, "dois")
        self.servidores[self.a].stop()  # o mesmo que o kill switch
        nome, msg = self.evento()
        self.assertEqual((nome, msg["acao"]), ("um", EVENTO_DESCONECTADO))
        um = self.ger.obter("um")
        self.assertEqual(um.estado, DESCONECTADO)
        self.assertTrue(um.ultimo_erro)
        self.assertEqual(self.ger.obter("dois").estado, CONECTADO)
        self.assertEqual(self.quem("dois"), "B")

    def test_reconectar_substitui_a_entrada_antiga_e_mantem_o_nome(self):
        self.conecta(self.a, "um")
        self.ger.obter("um").conn.close()
        self.assertTrue(esperar(lambda: self.ger.obter("um").estado == DESCONECTADO))
        self.assertEqual(self.conecta(self.a).nome, "um")
        self.assertEqual((self.nomes(), self.quem("um")), (["um"], "A"))

    def test_desconectar_tira_da_lista_e_libera_o_agente(self):
        self.conecta(self.a, "um")
        self.ger.desconectar("um")
        self.assertEqual(self.nomes(), [])
        self.assertEqual(self.conecta(self.a, "de-novo").estado, CONECTADO)

    def test_fechar_desconecta_todos_e_nao_aceita_mais(self):
        conexoes = [self.conecta(self.a).conn, self.conecta(self.b).conn]
        self.ger.fechar()
        self.assertFalse(any(c.connected for c in conexoes))
        self.assertTrue(all(a.estado == DESCONECTADO for a in self.ger.agentes()))
        with self.assertRaisesRegex(ValueError, "fechado"):
            self.conecta(self.a)

    def test_lista_lida_enquanto_outras_threads_conectam_e_desconectam(self):
        portas = [self.a, self.b, self.agente("C")]
        parar, erros = threading.Event(), []

        def mexer(porta):
            try:
                for _ in range(8):
                    nome = self.conecta(porta, "mesmo-nome").nome
                    self.ger.desconectar(nome)
                    time.sleep(0.01)
            except Exception as exc:
                erros.append(repr(exc))

        def ler():
            try:
                while not parar.is_set():
                    for agente in self.ger.agentes():
                        agente.endereco, agente.estado
            except Exception as exc:
                erros.append(repr(exc))

        leitores = [threading.Thread(target=ler) for _ in range(3)]
        escritores = [threading.Thread(target=mexer, args=(p,)) for p in portas]
        for t in leitores + escritores:
            t.start()
        for t in escritores:
            t.join(60)
        parar.set()
        for t in leitores:
            t.join(5)
        self.assertEqual(erros, [])
        self.assertEqual(self.nomes(), [])


class EmTodosTests(AgentesCase):
    def setUp(self):
        super().setUp()
        self.conecta(self.a, "um")
        self.conecta(self.b, "dois")

    def test_uma_resposta_por_agente(self):
        r = self.ger.em_todos(Acao.SYSINFO)
        self.assertEqual(list(r), ["um", "dois"])
        self.assertTrue(all(v["status"] == Status.OK and "hostname" in v["resultado"] for v in r.values()))

    def test_agente_lento_nao_segura_o_outro(self):
        liberar = threading.Event()
        self.addCleanup(liberar.set)
        self.servidores[self.a].handlers["QUEM"] = lambda msg: liberar.wait(10) and "A"
        ordem = []

        def respondeu(nome, resposta):
            ordem.append(nome)
            liberar.set()  # o lento só é liberado depois que o outro respondeu

        r = self.ger.em_todos("QUEM", timeout=8, ao_responder=respondeu)
        self.assertEqual(ordem, ["dois", "um"])
        self.assertEqual((r["um"]["resultado"], r["dois"]["resultado"]), ("A", "B"))

    def test_prazo_vale_por_agente(self):
        liberar = threading.Event()
        self.addCleanup(liberar.set)
        self.servidores[self.a].handlers["QUEM"] = lambda msg: liberar.wait(10)
        r = self.ger.em_todos("QUEM", timeout=0.5)
        self.assertEqual(r["um"]["status"], Status.ERRO)
        self.assertIn("TimeoutError", r["um"]["erro"])
        self.assertEqual(r["dois"]["resultado"], "B")

    def test_desconectados_ficam_de_fora(self):
        self.ger.obter("um").conn.close()
        self.assertTrue(esperar(lambda: self.ger.obter("um").estado == DESCONECTADO))
        self.assertEqual(list(self.ger.em_todos("QUEM")), ["dois"])


class ConsoleTests(AgentesCase):
    def setUp(self):
        super().setUp()
        self.mostrado, self.perguntas = [], []
        self.console = Console(
            self.ger, confirmar=lambda p: self.perguntas.append(p) or False, mostrar=self.mostrado.append
        )
        self.ex = self.console.executar

    def conecta_dois(self):
        self.ex(f"conectar 127.0.0.1 {self.a} um")
        self.ex(f"conectar 127.0.0.1:{self.b} dois")

    def test_ajuda_lista_os_comandos_novos(self):
        for comando in ("conectar", "agentes", "usar", "desconectar", "todos"):
            self.assertIn(comando, AJUDA)
        self.assertEqual(self.ex("ajuda"), AJUDA)

    def test_sem_agente(self):
        self.assertEqual(self.console.prompt, "(nenhum)> ")
        self.assertIn("nenhum agente", self.ex("agentes"))
        self.assertEqual(self.ex("todos info"), "nenhum agente conectado")
        with self.assertRaisesRegex(ValueError, "nenhum agente selecionado"):
            self.ex("info")

    def test_conectar_usar_e_prompt(self):
        self.conecta_dois()
        self.assertEqual(self.console.prompt, "um> ")  # o primeiro continua selecionado
        lista = self.ex("agentes")
        self.assertRegex(lista, r"(?m)^\* um\s+127\.0\.0\.1:\d+\s+conectado")
        self.assertRegex(lista, r"(?m)^  dois\s")
        self.assertIn("oi", self.ex("echo oi"))
        self.assertIn("dois", self.ex("usar dois"))
        self.assertEqual(self.console.prompt, "dois> ")
        self.servidores[self.b].handlers[Acao.ECHO] = lambda msg: "sou o B"
        self.assertIn("sou o B", self.ex("echo oi"))

    def test_desconectar_o_selecionado_passa_para_outro(self):
        self.conecta_dois()
        self.ex("desconectar um")
        self.assertEqual(self.console.prompt, "dois> ")
        self.ex("desconectar dois")
        self.assertEqual(self.console.prompt, "(nenhum)> ")

    def test_selecionado_que_caiu_avisa_e_nao_envia(self):
        self.conecta_dois()
        self.servidores[self.a].stop()
        self.assertTrue(esperar(lambda: self.ger.obter("um").estado == DESCONECTADO))
        with self.assertRaisesRegex(ValueError, "um está desconectado"):
            self.ex("info")
        self.assertIn("desconectado (", self.ex("agentes"))
        self.ex("usar dois")
        self.assertIn("Memória", self.ex("info"))

    def test_todos_mostra_cada_resposta_com_o_nome(self):
        self.conecta_dois()
        fim = self.ex(f'todos exec "{sys.executable}" -c "print(42)"')
        self.assertEqual(fim, "2 agente(s) responderam")
        self.assertEqual(sorted(t.splitlines()[0] for t in self.mostrado), ["== dois ==", "== um =="])
        self.assertTrue(all("42" in t and "código de saída: 0" in t for t in self.mostrado))
        self.mostrado.clear()
        self.ex("todos info")
        self.assertTrue(all("Memória" in t for t in self.mostrado))
        self.mostrado.clear()
        self.ex("todos ps python")
        self.assertTrue(all("PID" in t for t in self.mostrado))

    def test_todos_mostra_o_erro_de_um_agente(self):
        self.conecta_dois()
        del self.servidores[self.a].handlers[Acao.SYSINFO]
        self.ex("todos info")
        erro = next(t for t in self.mostrado if t.startswith("== um =="))
        self.assertIn("erro: ação desconhecida", erro)

    def test_kill_pergunta_dizendo_o_agente(self):
        self.ex(f"conectar 127.0.0.1 {self.a} um")
        self.ex(f"kill {os.getpid()}")
        self.assertRegex(self.perguntas[0], r"^\[um\] Encerrar PID \d+ \(")

    def test_uso_incorreto(self):
        for linha in ("conectar", "conectar 127.0.0.1 70000", "conectar 127.0.0.1:80 90",
                      "conectar 127.0.0.1 80 nome sobra", "conectar ::1", "usar", "desconectar",
                      "todos", "todos kill 1", "todos exec", "todos info demais"):
            saida = self.ex(linha)
            self.assertIn("uso:", saida, linha)
        self.assertEqual(self.nomes(), [])

    def test_conexao_inicial_segue_apesar_de_uma_falha(self):
        config = ControllerConfig(agentes=[f"127.0.0.1:{porta_fechada()}", f"127.0.0.1:{self.a}"])
        with self.assertLogs("teste.controlador", "ERROR"):
            _conectar_inicial(self.console, config, SILENCIOSO)
        self.assertEqual(self.nomes(), [HOSTNAME])
        self.assertEqual(self.console.selecionado, HOSTNAME)


class LogDoControladorTests(AgentesCase):
    def test_cada_comando_no_log_diz_o_agente(self):
        with self.assertLogs("teste.controlador", "INFO") as logs:
            self.conecta(self.a, "um").conn.request("QUEM")
        todo = "\n".join(logs.output)
        self.assertIn(f"enviado QUEM a 127.0.0.1:{self.a}", todo)
        self.assertIn(f"recebido QUEM de 127.0.0.1:{self.a}", todo)


class ConfigTests(unittest.TestCase):
    def test_lista_de_agentes_valida(self):
        c = ControllerConfig(agentes=["10.0.0.1", "lab-pc-02:6000"])
        self.assertEqual(c.agentes, ("10.0.0.1", "lab-pc-02:6000"))
        self.assertEqual(ControllerConfig().agentes, ())

    def test_lista_de_agentes_invalida(self):
        for ruim in ("10.0.0.1", [1], [""], ["a b"], ["host:0"], ["host:70000"], ["host:x"],
                     ["a", "a"], ["A:1", "a:1"], ["host\n"], [f"h{n}" for n in range(65)]):
            with self.assertRaisesRegex(ConfigError, "agentes", msg=repr(ruim)[:60]):
                ControllerConfig(agentes=ruim)

    def test_separar_endereco(self):
        self.assertEqual(separar_endereco("h", 5055), ("h", 5055))
        self.assertEqual(separar_endereco("10.0.0.1:80", 5055), ("10.0.0.1", 80))
        with self.assertRaises(ValueError):
            separar_endereco("h:", 5055)

    def test_host_na_linha_de_comando_ignora_a_lista(self):
        with tempfile.TemporaryDirectory() as pasta:
            arquivo = Path(pasta) / "c.json"
            arquivo.write_text(json.dumps({"controlador": {"agentes": ["10.0.0.1"]}}), encoding="utf-8")
            self.assertEqual(_config_da_linha_de_comando(["--config", str(arquivo)]).agentes, ("10.0.0.1",))
            c = _config_da_linha_de_comando(["--config", str(arquivo), "--host", "9.9.9.9"])
            self.assertEqual((c.agentes, c.host), ((), "9.9.9.9"))


if __name__ == "__main__":
    unittest.main()
