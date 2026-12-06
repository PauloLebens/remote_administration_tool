"""CLI provisória do controlador (a interface PySide6 vem na Etapa 8).

Comandos: ajuda | info | exec <cmd> | ls [caminho] | get <remoto> [local]
          | put <local> [remoto] | ps [filtro] | kill <pid> [forcar] | tela [arquivo]
          | echo <texto>
          | conectar | agentes | usar | desconectar | todos | sair
"""

import argparse
import base64
import json
import logging
import queue
import shlex
import sys
import threading
from pathlib import Path
from typing import Any, Callable

from controller.confianca import AgentesConhecidos, IdentidadeRecusada, Verificador, VerificadorFixo
from controller.connection import EVENTO_DESCONECTADO, Connection
from controller.gerenciador import CONECTADO, Agente, Gerenciador
from controller.transfer import TransferError, download, upload
from shared.auth import get_secret
from shared.config import ConfigError, ControllerConfig, separar_endereco
from shared.log import setup_logging
from shared.protocol import Acao, Status

AJUDA = """\
  info                       informações do sistema do agente
  exec <comando>             executa um comando de shell no agente
  ls [caminho]               lista um diretório do agente
  get <remoto> [local]       baixa um arquivo do agente (verifica SHA-256)
  put <local> [remoto]       envia um arquivo ao agente (verifica SHA-256)
  ps [filtro]                lista os processos do agente (* marca o próprio agente)
  kill <pid> [forcar]        encerra um processo do agente (pede confirmação)
  tela [arquivo.jpg]         captura a tela do agente e salva a imagem
  mouse <x> <y>              move o cursor do agente (coordenadas absolutas)
  mouse rel <dx> <dy>        move o cursor em relação à posição atual
  click [esq|dir|meio] [duplo]  clica na posição atual do cursor
  scroll <dy> [dx]           rola a roda do mouse (dy positivo = para cima)
  digitar <texto>            digita o texto na máquina do agente
  combo <tecla> [tecla...]   pressiona teclas juntas (ex.: combo ctrl c)
  echo <texto>               teste de ida e volta

Vários agentes (os comandos acima valem para o agente selecionado, mostrado no prompt):
  conectar <host> [porta] [nome]  abre mais uma conexão
  agentes                    lista os agentes (* marca o selecionado)
  usar <nome>                seleciona outro agente
  desconectar <nome>         fecha uma conexão
  todos <comando>            roda info, exec <cmd> ou ps [filtro] em todos ao mesmo tempo
  sair                       encerra todas as conexões"""


def separar_argumentos(texto: str) -> list[str]:
    """Separa os argumentos de um comando como o shell, com aspas para juntar espaços, mas
    com a barra invertida literal: nos caminhos do Windows ela é separador, e não escape.
    Levanta ValueError se faltar fechar uma aspa.
    """
    analisador = shlex.shlex(texto, posix=True)
    analisador.whitespace_split = True
    analisador.commenters = ""
    analisador.escape = ""
    return list(analisador)


def _tamanho(n: float) -> str:
    """Formata uma quantidade de bytes de forma legível (ex.: 195.3 KB)."""
    for unidade in ("B", "KB", "MB", "GB"):
        if n < 1024 or unidade == "GB":
            return f"{n:.0f} {unidade}" if unidade == "B" else f"{n:.1f} {unidade}"
        n /= 1024
    return ""


def _resultado(resp: dict[str, Any]) -> Any:
    """Extrai o `resultado` de uma resposta. Se o agente respondeu erro, levanta
    TransferError com a mensagem dele.
    """
    if resp.get("status") != Status.OK:
        raise TransferError(resp.get("erro", "erro desconhecido"))
    return resp["resultado"]


def formatar_info(i: dict[str, Any]) -> str:
    """Texto legível do resultado do SYSINFO: host, SO, CPU, memória e discos."""
    so, cpu, mem = i["so"], i["cpu"], i["memoria"]
    linhas = [
        f"{i['hostname']}  ({i['usuario']})",
        f"SO:       {so['sistema']} {so['release']} {so['arquitetura']}",
        f"CPU:      {cpu['nucleos_logicos']} núcleos, uso {cpu['uso_percentual']}%",
        f"Memória:  {_tamanho(mem['usada'])} de {_tamanho(mem['total'])} ({mem['percentual']}%)",
        "Discos:",
    ]
    for d in i["discos"]:
        linhas.append(f"  {d['ponto']:<28} {_tamanho(d['usado']):>9} / {_tamanho(d['total']):<9} {d['percentual']}%")
    return "\n".join(linhas)


def formatar_ls(r: dict[str, Any]) -> str:
    """Texto legível do resultado do LS: permissões, tamanho, data e nome (diretórios com `/`)."""
    linhas = [r["caminho"] + ("/" if r["e_diretorio"] else "")]
    for e in r["entradas"]:
        if "erro" in e:
            linhas.append(f"  ?  {e['nome']}  ({e['erro']})")
            continue
        nome = e["nome"] + ("/" if e["tipo"] == "dir" else "")
        if e["tipo"] == "link":
            nome += f" -> {e.get('link_para', '?')}"
        linhas.append(f"  {e['permissoes']}  {_tamanho(e['tamanho']):>9}  {e['modificado'][:19]}  {nome}")
    if r["truncado"]:
        linhas.append("  … listagem cortada (diretório muito grande)")
    return "\n".join(linhas)


def formatar_ps(r: dict[str, Any]) -> str:
    """Tabela legível do resultado do PS: PID, usuário, CPU, memória e nome.

    O processo do próprio agente leva um `*`. Campos que o agente não pôde ler viram `?`.
    """
    if not r["processos"]:
        return "nenhum processo encontrado"
    linhas = [f"  {'PID':>7}  {'Usuário':<22}  {'CPU%':>6}  {'Memória':>9}  Nome"]
    for p in r["processos"]:
        marca = "*" if p["pid"] == r["pid_agente"] else " "
        usuario = p["usuario"] or "?"
        cpu = "?" if p["cpu_percentual"] is None else f"{p['cpu_percentual']:.1f}"
        memoria = "?" if p["memoria_rss"] is None else _tamanho(p["memoria_rss"])
        linhas.append(
            f"{marca} {p['pid']:>7}  {usuario[-22:]:<22}  {cpu:>6}  {memoria:>9}  {p['nome'] or '?'}"
        )
    if r["truncado"]:
        linhas.append(f"  … mostrando {len(r['processos'])} de {r['total']} processos (use um filtro)")
    else:
        linhas.append(f"  {r['total']} processo(s)")
    return "\n".join(linhas)


def formatar_exec(r: dict[str, Any]) -> str:
    """Texto legível do resultado do EXEC: saída, erro padrão, código de saída e duração."""
    saida = r["stdout"] + (f"[stderr]\n{r['stderr']}" if r["stderr"] else "")
    notas = [f"código de saída: {r['codigo']}", f"{r['tempo_s']}s"]
    if r["expirou"]:
        notas.append("EXPIROU (comando encerrado)")
    if r["truncado"]:
        notas.append("saída truncada")
    return f"{saida.rstrip()}\n({', '.join(notas)})"


def formatar_agentes(agentes: list[Agente], selecionado: str | None) -> str:
    """Lista dos agentes com endereço e estado; `*` marca o selecionado."""
    if not agentes:
        return "nenhum agente (use: conectar <host> [porta] [nome])"
    largura = max(20, *(len(a.nome) for a in agentes))
    linhas = [f"  {'Nome':<{largura}}  {'Endereço':<22}  Estado"]
    for a in agentes:
        marca = "*" if a.nome == selecionado else " "
        motivo = f" ({a.ultimo_erro})" if a.estado != CONECTADO and a.ultimo_erro else ""
        linhas.append(f"{marca} {a.nome:<{largura}}  {a.endereco:<22}  {a.estado}{motivo}")
    return "\n".join(linhas)


def _comando_kill(conn: Connection, resto: str, confirmar: Callable[[str], bool] | None) -> str:
    """`kill <pid> [forcar]`: mostra qual processo é e só envia o KILL depois da confirmação.

    O nome vem de um PS feito na hora, para o operador conferir o que vai encerrar. Sem
    `confirmar` (quem chama não tem como perguntar) nada é enviado.
    """
    uso = "uso: kill <pid> [forcar]"
    partes = resto.split()
    forcar = len(partes) == 2 and partes[1].lower() in ("forcar", "forçar")
    if len(partes) != 1 and not forcar:
        return uso
    try:
        pid = int(partes[0])
    except ValueError:
        return uso

    lista = _resultado(conn.request(Acao.PS, {"limite": 5000}))
    alvo = next((p for p in lista["processos"] if p["pid"] == pid), None)
    if alvo is None and not lista["truncado"]:
        return f"nenhum processo com o PID {pid} no agente"
    nome = (alvo or {}).get("nome") or "nome desconhecido"
    acao = "Encerrar à força" if forcar else "Encerrar"
    if confirmar is None or not confirmar(f"{acao} PID {pid} ({nome})?"):
        return "cancelado: nada foi enviado"

    r = _resultado(conn.request(Acao.KILL, {"pid": pid, "forcar": forcar}))
    if r["encerrado"]:
        return f"PID {r['pid']} ({r['nome']}) encerrado{' à força' if r['forcado'] else ''}"
    dica = "" if r["forcado"] else f"; tente: kill {r['pid']} forcar"
    return f"PID {r['pid']} ({r['nome']}) não terminou a tempo{dica}"


def decodificar_captura(resultado: dict[str, Any]) -> bytes:
    """Devolve os bytes do JPEG de uma resposta SCREENSHOT.

    Levanta TransferError se a resposta não traz uma imagem JPEG válida em base64.
    """
    if resultado.get("formato") != "jpeg":
        raise TransferError(f"formato de imagem desconhecido: {resultado.get('formato')!r}")
    try:
        return base64.b64decode(resultado["dados"], validate=True)
    except (KeyError, TypeError, ValueError) as exc:
        raise TransferError(f"imagem inválida na resposta: {exc}") from exc


def _comando_tela(conn: Connection, resto: str, config: ControllerConfig) -> str:
    """`tela [arquivo]`: captura a tela do agente e grava o JPEG. Sem arquivo, grava na
    pasta de downloads da configuração, com o nome tela.jpg.
    """
    try:
        args = separar_argumentos(resto)
    except ValueError as exc:
        return f"argumentos inválidos: {exc}"
    if len(args) > 1:
        return "uso: tela [arquivo.jpg]"
    resultado = _resultado(conn.request(Acao.SCREENSHOT, {}))
    dados = decodificar_captura(resultado)
    if args:
        destino = Path(args[0])
    else:
        pasta = Path(config.pasta_downloads)
        pasta.mkdir(parents=True, exist_ok=True)
        destino = pasta / "tela.jpg"
    destino.write_bytes(dados)
    return (
        f"tela salva em {destino} ({resultado['largura']}x{resultado['altura']}, "
        f"original {resultado['largura_original']}x{resultado['altura_original']}, {_tamanho(len(dados))})"
    )


def _comando_entrada(conn: Connection, cmd: str, resto: str) -> str:
    """Traduz os comandos de mouse e teclado da CLI em pedidos ao agente.

    Devolve o texto a mostrar, ou uma mensagem de uso se os argumentos não fecham.
    Erros do agente (tecla desconhecida, agente sem entrada...) viram TransferError.
    """
    try:
        partes = separar_argumentos(resto) if cmd != "digitar" else []
    except ValueError as exc:
        return f"argumentos inválidos: {exc}"

    def inteiros(textos: list[str]) -> list[int] | None:
        """Converte os argumentos em inteiros, ou None se algum não for número."""
        try:
            return [int(t) for t in textos]
        except ValueError:
            return None

    if cmd == "mouse":
        relativo = partes[:1] == ["rel"]
        n = inteiros(partes[1:] if relativo else partes)
        if n is None or len(n) != 2:
            return "uso: mouse <x> <y>   ou   mouse rel <dx> <dy>"
        r = _resultado(conn.request(Acao.MOUSE_MOVE, {"x": n[0], "y": n[1], "abs": not relativo}))
        return f"cursor em ({r['x']}, {r['y']})"
    if cmd == "click":
        args: dict[str, Any] = {}
        for p in partes:
            if p.lower() == "duplo":
                args["duplo"] = True
            else:
                args["botao"] = p
        r = _resultado(conn.request(Acao.MOUSE_CLICK, args))
        return f"clique {'duplo ' if r['duplo'] else ''}{r['botao']}"
    if cmd == "scroll":
        n = inteiros(partes)
        if n is None or not 1 <= len(n) <= 2:
            return "uso: scroll <dy> [dx]"
        r = _resultado(conn.request(Acao.MOUSE_SCROLL, {"dy": n[0], "dx": n[1] if len(n) > 1 else 0}))
        return f"rolou dy={r['dy']} dx={r['dx']}"
    if cmd == "digitar":
        if not resto:
            return "uso: digitar <texto>"
        r = _resultado(conn.request(Acao.KEY, {"texto": resto}))
        return f"digitados: {r['digitados']} caracteres"
    # combo
    if not partes:
        return "uso: combo <tecla> [tecla...]   (ex.: combo ctrl c)"
    r = _resultado(conn.request(Acao.KEY, {"combo": partes}))
    return f"combo: {'+'.join(r['combo'])}"


def executar(
    conn: Connection,
    linha: str,
    progresso=None,
    config: ControllerConfig | None = None,
    confirmar: Callable[[str], bool] | None = None,
) -> str:
    """Executa uma linha de comando do operador e devolve o texto a mostrar.

    `config` define o timeout do `exec` e a pasta de destino padrão do `get`. `confirmar`
    recebe uma pergunta e devolve True só se o operador concordar; sem ela o `kill` não é
    enviado. Levanta TransferError/TimeoutError/ConnectionError/OSError em caso de falha;
    quem chama decide como exibir.
    """
    config = config or ControllerConfig()
    partes = linha.strip().split(None, 1)
    if not partes:
        return ""
    cmd, resto = partes[0].lower(), (partes[1] if len(partes) > 1 else "")

    if cmd == "ajuda":
        return AJUDA
    if cmd == "info":
        return formatar_info(_resultado(conn.request(Acao.SYSINFO)))
    if cmd == "echo":
        return json.dumps(_resultado(conn.request(Acao.ECHO, {"texto": resto})), ensure_ascii=False)
    if cmd == "exec":
        if not resto:
            return "uso: exec <comando>"
        return formatar_exec(
            _resultado(conn.request(Acao.EXEC, {"cmd": resto}, timeout=config.timeout_exec))
        )
    if cmd == "ls":
        return formatar_ls(_resultado(conn.request(Acao.LS, {"caminho": resto.strip() or "."})))
    if cmd in ("get", "put"):
        try:
            args = separar_argumentos(resto)
        except ValueError as exc:
            return f"argumentos inválidos: {exc}"
        if not 1 <= len(args) <= 2:
            return f"uso: {cmd} <{'remoto' if cmd == 'get' else 'local'}> [{'local' if cmd == 'get' else 'remoto'}]"
        if cmd == "get":
            if len(args) > 1:
                destino = Path(args[1])
            else:  # sem caminho local: vai para a pasta de downloads da configuração
                pasta = Path(config.pasta_downloads)
                pasta.mkdir(parents=True, exist_ok=True)
                destino = pasta / Path(args[0]).name
            r = download(conn, args[0], destino, progresso=progresso)
            return f"baixado: {r['caminho']} ({_tamanho(r['tamanho'])}, sha256 {r['sha256'][:16]}… conferido)"
        r = upload(conn, args[0], args[1] if len(args) > 1 else Path(args[0]).name, progresso=progresso)
        return f"enviado: {r['caminho']} ({_tamanho(r['tamanho'])}, sha256 {r['sha256'][:16]}… conferido)"
    if cmd == "ps":
        args_ps = {"filtro": resto.strip()} if resto.strip() else {}
        return formatar_ps(_resultado(conn.request(Acao.PS, args_ps)))
    if cmd == "kill":
        return _comando_kill(conn, resto, confirmar)
    if cmd == "tela":
        return _comando_tela(conn, resto, config)
    if cmd in ("mouse", "click", "scroll", "digitar", "combo"):
        return _comando_entrada(conn, cmd, resto)
    return f"comando desconhecido: {cmd} (digite 'ajuda')"


class Console:
    """Estado da CLI: qual agente está selecionado e os comandos sobre a lista de agentes.

    Os comandos de um agente só (info, exec, ls...) vão para o selecionado, por `executar`.
    """

    def __init__(
        self,
        gerenciador: Gerenciador,
        progresso=None,
        confirmar: Callable[[str], bool] | None = None,
        mostrar: Callable[[str], None] = print,
    ) -> None:
        """`confirmar` é a pergunta antes de ações destrutivas; `mostrar` exibe as respostas
        que chegam antes do fim de um comando (as do `todos`).
        """
        self.gerenciador = gerenciador
        self.progresso = progresso
        self.confirmar = confirmar
        self.mostrar = mostrar
        self.selecionado: str | None = None

    @property
    def prompt(self) -> str:
        """O prompt mostra o agente selecionado, para o operador saber onde vai mexer."""
        return f"{self.selecionado or '(nenhum)'}> "

    def conectar(self, host: str, porta: int | None = None, nome: str | None = None) -> Agente:
        """Abre uma conexão. Ela vira a selecionada se não houver outra utilizável."""
        agente = self.gerenciador.conectar(host, porta, nome)
        atual = next((a for a in self.gerenciador.agentes() if a.nome == self.selecionado), None)
        if atual is None or atual.estado != CONECTADO or atual.nome == agente.nome:
            self.selecionado = agente.nome
        return agente

    def executar(self, linha: str) -> str:
        """Executa uma linha do operador e devolve o texto a mostrar.

        Levanta ValueError (nome ou estado do agente) e as mesmas exceções de `executar`.
        """
        partes = linha.strip().split(None, 1)
        if not partes:
            return ""
        cmd, resto = partes[0].lower(), (partes[1].strip() if len(partes) > 1 else "")
        if cmd == "ajuda":
            return AJUDA
        if cmd == "agentes":
            return formatar_agentes(self.gerenciador.agentes(), self.selecionado)
        if cmd == "conectar":
            return self._comando_conectar(resto)
        if cmd == "usar":
            if not resto:
                return "uso: usar <nome>"
            agente = self.gerenciador.obter(resto)
            self.selecionado = agente.nome
            return f"agente selecionado: {agente.nome} ({agente.endereco}, {agente.estado})"
        if cmd == "desconectar":
            return self._comando_desconectar(resto)
        if cmd == "todos":
            return self._comando_todos(resto)

        agente = self._atual()
        confirmar = None
        if self.confirmar is not None:  # a pergunta diz em qual máquina a ação vai acontecer
            confirmar = lambda pergunta: self.confirmar(f"[{agente.nome}] {pergunta}")
        return executar(agente.conn, linha, self.progresso, self.gerenciador.config, confirmar)

    def _atual(self) -> Agente:
        """O agente selecionado, se estiver conectado."""
        if self.selecionado is None:
            raise ValueError("nenhum agente selecionado (use 'conectar' ou 'usar <nome>')")
        agente = self.gerenciador.obter(self.selecionado)
        if agente.estado != CONECTADO:
            raise ValueError(
                f"{agente.nome} está desconectado ({agente.ultimo_erro}); "
                "use 'usar <nome>' para outro ou 'conectar' para reconectar"
            )
        return agente

    def _comando_conectar(self, resto: str) -> str:
        """`conectar <host> [porta] [nome]`; o host também pode vir como `host:porta`."""
        uso = "uso: conectar <host> [porta] [nome]"
        partes = resto.split()
        if not 1 <= len(partes) <= 3:
            return uso
        try:
            host, porta = separar_endereco(partes[0], self.gerenciador.config.porta)
        except ValueError as exc:
            return f"{exc}\n{uso}"
        extras = partes[1:]
        if extras and extras[0].isdecimal():
            porta = int(extras.pop(0))
            if ":" in partes[0] or not 0 < porta <= 65535:
                return uso
        if len(extras) > 1:
            return uso
        agente = self.conectar(host, porta, extras[0] if extras else None)
        return f"conectado: {agente.nome} ({agente.endereco})"

    def _comando_desconectar(self, nome: str) -> str:
        """`desconectar <nome>`; se era o selecionado, passa para outro conectado."""
        if not nome:
            return "uso: desconectar <nome>"
        self.gerenciador.desconectar(nome)
        if nome == self.selecionado:
            self.selecionado = next(
                (a.nome for a in self.gerenciador.agentes() if a.estado == CONECTADO), None
            )
        return f"desconectado: {nome}"

    def _comando_todos(self, resto: str) -> str:
        """`todos info | exec <cmd> | ps [filtro]`: mostra cada resposta assim que chega."""
        partes = resto.split(None, 1)
        cmd = partes[0].lower() if partes else ""
        argumento = partes[1].strip() if len(partes) > 1 else ""
        if cmd == "info" and not argumento:
            acao, args, formatar = Acao.SYSINFO, {}, formatar_info
        elif cmd == "exec" and argumento:
            acao, args, formatar = Acao.EXEC, {"cmd": argumento}, formatar_exec
        elif cmd == "ps":
            acao, args, formatar = Acao.PS, {"filtro": argumento} if argumento else {}, formatar_ps
        else:
            return "uso: todos info | todos exec <comando> | todos ps [filtro]"

        def ao_responder(nome: str, resposta: dict[str, Any]) -> None:
            try:
                texto = formatar(_resultado(resposta))
            except TransferError as exc:
                texto = f"erro: {exc}"
            self.mostrar(f"== {nome} ==\n{texto}")

        respostas = self.gerenciador.em_todos(acao, args, ao_responder=ao_responder)
        if not respostas:
            return "nenhum agente conectado"
        return f"{len(respostas)} agente(s) responderam"


def _perguntar_no_terminal(host: str, porta: int, fingerprint: str) -> bool:
    """Primeira conexão com este agente: mostra a impressão digital e pede a confirmação.

    O operador deve comparar com a que aparece NA JANELA DO AGENTE. Só 's' ou 'sim' confirma;
    qualquer outra resposta (ou Enter) recusa, e sem terminal a resposta é sempre 'não'.
    """
    print(f"\nPrimeira conexão com {host}:{porta}.")
    print("Impressão digital (SHA-256) apresentada pelo agente:")
    print(f"  {fingerprint}")
    print("Confira se é IGUAL à que aparece na janela do agente. Se for diferente, não confie.")
    try:
        resposta = input("Confiar neste agente e salvar a impressão digital? [s/N] ")
    except EOFError:
        return False
    return resposta.strip().lower() in ("s", "sim")


def _confirmar_no_terminal(pergunta: str) -> bool:
    """Pergunta antes de uma ação destrutiva. Só 's' ou 'sim' confirma; qualquer outra
    resposta (ou Enter) cancela, e sem terminal a resposta é sempre 'não'.
    """
    try:
        resposta = input(f"{pergunta} [s/N] ")
    except EOFError:
        return False
    return resposta.strip().lower() in ("s", "sim")


def criar_verificador(config: ControllerConfig) -> Verificador:
    """Como o controlador decide em quem confiar: impressão digital fixada na configuração, se
    houver; senão a lista de agentes já confirmados, perguntando pelos desconhecidos.
    """
    if config.fingerprint_agente:
        return VerificadorFixo(config.fingerprint_agente)
    return AgentesConhecidos(config.arquivo_agentes_conhecidos, _perguntar_no_terminal)


def _conectar_inicial(console: Console, config: ControllerConfig, log: logging.Logger) -> None:
    """Conecta os agentes da configuração (`agentes`) ou, sem a lista, `host` e `porta`.

    A falha de um não impede os outros.
    """
    enderecos = [separar_endereco(a, config.porta) for a in config.agentes]
    for host, porta in enderecos or [(config.host, config.porta)]:
        try:
            agente = console.conectar(host, porta)
        except IdentidadeRecusada as exc:
            log.error("conexão recusada, a identidade do agente não foi aceita:\n%s", exc)
        except ConnectionError as exc:  # TLS, credenciais, agente ocupado...
            log.error("%s", exc)
        except OSError as exc:
            log.error("não foi possível conectar a %s:%d (%s) — o agente está rodando?", host, porta, exc)
        except ValueError as exc:
            log.error("%s", exc)
        else:
            print(f"Conectado a {agente.endereco} ({agente.nome}).")


def run_controller(config: ControllerConfig) -> None:
    """Laço interativo da CLI: conecta aos agentes e lê comandos do operador até 'sair'.

    Se nenhuma conexão inicial der certo, encerra.
    """
    log = setup_logging("controlador", config.arquivo_log)
    gerenciador = Gerenciador(
        secret=get_secret(), verificador=criar_verificador(config), config=config, log=log
    )
    mostrou_progresso: list[bool] = []

    def progresso(feito: int, total: int) -> None:
        """Desenha a porcentagem da transferência na mesma linha (stderr)."""
        mostrou_progresso.append(True)
        pct = 100 if total == 0 else feito * 100 // total
        print(f"\r  {pct:3d}%  {_tamanho(feito)} / {_tamanho(total)}", end="", file=sys.stderr, flush=True)

    console = Console(gerenciador, progresso, _confirmar_no_terminal)
    _conectar_inicial(console, config, log)
    if not gerenciador.agentes():
        return

    done = threading.Event()

    def mensagens_avulsas() -> None:  # eventos que não são resposta a um `request`
        """Thread que mostra os eventos de todos os agentes e avisa quando um cai. As
        respostas dos comandos não passam por aqui: voltam direto pelo request.
        """
        while not done.is_set():
            try:
                nome, msg = gerenciador.eventos.get(timeout=0.2)
            except queue.Empty:
                continue
            if done.is_set():  # saindo: fechar as conexões não é novidade
                break
            if msg["acao"] != EVENTO_DESCONECTADO:
                print(f"\n[{nome}] {json.dumps(msg, indent=2, ensure_ascii=False)}")
                continue
            lista = gerenciador.agentes()
            if any(a.nome == nome for a in lista):  # o `desconectar` do operador não é avisado
                print(f"\n[{nome}] conexão encerrada: {msg['args']['motivo']}")
                if not any(a.estado == CONECTADO for a in lista):
                    print("(nenhum agente conectado: use 'conectar' ou 'sair')")

    threading.Thread(target=mensagens_avulsas, daemon=True).start()

    print("Digite 'ajuda' para ver os comandos.")
    try:
        while True:
            linha = input(console.prompt)
            if linha.strip().lower() == "sair":
                break
            try:
                saida = console.executar(linha)
                if mostrou_progresso:  # termina a linha da barra de progresso
                    print(file=sys.stderr)
                    mostrou_progresso.clear()
                if saida:
                    print(saida)
            except (TransferError, ValueError, OSError) as exc:  # TimeoutError é um OSError
                print(f"\nerro: {exc}")
    except (EOFError, KeyboardInterrupt):
        pass
    finally:
        done.set()
        gerenciador.fechar()


def _config_da_linha_de_comando(argv: list[str] | None = None) -> ControllerConfig:
    """Monta a configuração: padrões, depois o arquivo, depois os argumentos informados.

    Sai com mensagem clara (sem traceback) se algo estiver inválido.
    """
    ap = argparse.ArgumentParser(description="Controlador de administração remota")
    ap.add_argument("--config", help="arquivo JSON de configuração (padrão: ./config.json se existir)")
    ap.add_argument("--host", help="endereço do agente (ignora a lista `agentes` da configuração)")
    ap.add_argument("--port", type=int, help="porta do agente")
    ap.add_argument(
        "--fingerprint",
        help="impressão digital (SHA-256) esperada do agente; só ele será aceito (sem perguntar)",
    )
    args = ap.parse_args(argv)
    try:
        return ControllerConfig.carregar(args.config).com(
            host=args.host, porta=args.port, fingerprint_agente=args.fingerprint,
            agentes=() if args.host else None,
        )
    except ConfigError as exc:
        sys.exit(f"configuração inválida: {exc}")


if __name__ == "__main__":
    run_controller(_config_da_linha_de_comando())
