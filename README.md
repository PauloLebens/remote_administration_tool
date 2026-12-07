# Ferramenta de administração remota (Trabalho Final de Sistemas Operacionais)

Trabalho final de Sistemas Operacionais (UNOCHAPECÓ): um **agente** e um **controlador** que
conversam por TCP com TLS 1.3. O controlador envia comandos (executar um comando de shell,
listar e transferir arquivos, listar e encerrar processos, mover o mouse e digitar) e o agente
os executa na máquina onde está rodando.

É uma ferramenta **assumidamente visível e consentida**, no espírito de um VNC didático. O que a
separa de um malware são as regras da Seção 3 do enunciado, que o código cumpre e os testes
cobrem. Elas estão resumidas em [Regras de transparência](#regras-de-transparência).

> **Use só em máquinas do grupo ou do laboratório, com o consentimento de quem está diante delas.**

## Sumário

1. [Requisitos](#requisitos)
2. [Instalação](#instalação)
3. [Como executar](#como-executar)
4. [Comandos do controlador](#comandos-do-controlador)
5. [Configuração](#configuração)
6. [Regras de transparência](#regras-de-transparência)
7. [Testes](#testes)
8. [Estrutura do projeto](#estrutura-do-projeto)
9. [Requisitos do enunciado](#requisitos-do-enunciado)
10. [Limitações conhecidas](#limitações-conhecidas)
11. [Outros documentos](#outros-documentos)

## Requisitos

- Python **3.14** e o gerenciador [uv](https://docs.astral.sh/uv).
- Uma tela na máquina do agente: sem ambiente gráfico ele se recusa a rodar, porque o aviso
  na tela é obrigatório.
- Para duas máquinas: elas precisam se enxergar na rede (rede do laboratório ou local) e a porta
  do agente (padrão **5055**) deve estar liberada no firewall.

Desenvolvido e testado no **Windows 11**. Os scripts de macOS (`.command`) existem, mas não foram
verificados nesta versão; no Linux o agente deve rodar com os comandos manuais abaixo, também
sem verificação.

## Instalação

```bash
git clone https://github.com/PauloLebens/remote_administration_tool.git
cd remote_administration_tool
uv sync
```

O `uv sync` cria o ambiente em `.venv` e instala as dependências (`cryptography`, `psutil`,
`pyside6`, `pynput`, `mss` e `pillow`).

## Como executar

### 1. Combinar o segredo compartilhado

Agente e controlador precisam do mesmo segredo; sem ele o agente derruba a conexão. O segredo
**nunca vai para o Git nem para o chat**. Há três formas, da mais cômoda à mais simples:

- **Arquivo `segredo.local`** na pasta do projeto, com o segredo na primeira linha. Os scripts de
  início o leem sozinhos. O modelo é `segredo.local.example`; copie e troque o conteúdo:

  ```bash
  cp segredo.local.example segredo.local
  ```

  O arquivo está no `.gitignore`.
- **Variável de ambiente `RAT_SECRET`**.
- **Digitando quando o programa pedir**, sem que apareça na tela.

### 2. Iniciar o agente (na máquina controlada)

Duplo clique em `iniciar_agente.bat` (Windows) ou `iniciar_agente.command` (macOS). Manualmente:

```powershell
$env:PYTHONPATH = "src"; .venv\Scripts\python.exe -m agent.agent
```

```bash
PYTHONPATH=src .venv/bin/python -m agent.agent
```

Opções: `--port <porta>`, `--host <interface>`, `--raiz <pasta>` (restringe listar e transferir
arquivos a essa pasta; **não** restringe o `exec`) e `--config <arquivo>`.

O agente abre uma **janela sempre visível** com os endereços em que ele aceita conexões e a
**impressão digital** do seu certificado. Enquanto há um controlador conectado, ela fica
**vermelha**, com o aviso de controle remoto e o endereço dele. Na primeira execução ele gera o certificado em `certs/` (a chave privada nunca deve
ser compartilhada).

No Windows, na primeira vez, o firewall pergunta se o programa pode receber conexões: permita
**só em redes privadas**.

### 3. Iniciar o controlador (na máquina do operador)

**Interface gráfica**: duplo clique em `iniciar_controlador_gui.bat` (ou `.command`), ou:

```powershell
$env:PYTHONPATH = "src"; .venv\Scripts\python.exe -m controller.ui.app
```

Na janela, clique em **+ Novo**, informe o endereço do agente (`ip` ou `ip:porta`) e o segredo.
Ela tem abas de Visão geral, Terminal, Arquivos, Processos e Tela remota (prévia da tela do
agente, com botão **Atualizar** e modo **Ao vivo**, mais mouse e teclado). Dá para conectar
vários agentes e alternar entre eles na lista lateral.

**Console de texto**: duplo clique em `iniciar_controlador.bat` (ou `.command`), ou:

```powershell
$env:PYTHONPATH = "src"; .venv\Scripts\python.exe -m controller.controller --host 192.168.0.20
```

Opções: `--host`, `--port`, `--fingerprint <sha256>` e `--config <arquivo>`. No prompt, digite
`ajuda` para ver os comandos (próxima seção).

### 4. Conferir a identidade do agente (primeira conexão)

Na primeira conexão o controlador mostra a **impressão digital** (SHA-256) do certificado do
agente e pede confirmação. **Compare com a que aparece na janela do agente**, como se faz com a
chave de host do SSH. Só confirme se forem iguais. A confirmação fica em
`agentes_conhecidos.json`; se o certificado do agente mudar depois, a conexão é **recusada** e o
controlador explica o motivo. Para fixar a identidade de antemão, use `--fingerprint` (ou
`fingerprint_agente` no `config.json`).

### 5. Encerrar

O operador do controlador encerra com `sair` (console) ou fechando a janela. Quem está na
máquina do agente pode encerrar **a qualquer momento**, por qualquer destes caminhos:

| Caminho | Quando vale |
|---|---|
| Botão **Encerrar sessão e sair** da janela do agente | sempre |
| `Ctrl+Shift+K` | com a janela do agente em foco |
| `Ctrl+Alt+Shift+K` (macOS: `Control+Option+Shift+K`) | de qualquer lugar (atalho global) |
| `Ctrl+C` no terminal que iniciou o agente | sempre |

## Comandos do controlador

No console de texto (a interface gráfica oferece o mesmo pelas abas):

| Comando | O que faz |
|---|---|
| `info` | SO, usuário, hostname, CPU, memória e discos do agente |
| `exec <comando>` | executa um comando de shell e mostra saída, erro e código de saída |
| `ls [caminho]` | lista um diretório do agente |
| `get <remoto> [local]` | baixa um arquivo (verifica o SHA-256) |
| `put <local> [remoto]` | envia um arquivo (verifica o SHA-256) |
| `ps [filtro]` | lista os processos por uso de CPU; `*` marca o próprio agente |
| `kill <pid> [forcar]` | encerra um processo, depois de mostrar qual é e pedir confirmação |
| `tela [arquivo.jpg]` | captura a tela do agente e grava em JPEG (padrão: `tela.jpg` na pasta de downloads) |
| `mouse <x> <y>` / `mouse rel <dx> <dy>` | move o cursor (absoluto ou relativo) |
| `click [esq\|dir\|meio] [duplo]` | clica na posição atual |
| `scroll <dy> [dx]` | rola a roda do mouse |
| `digitar <texto>` | digita o texto no agente |
| `combo <tecla> [tecla...]` | combinação de teclas, por exemplo `combo ctrl c` |
| `echo <texto>` | teste de ida e volta |
| `conectar <host> [porta] [nome]` | abre mais uma conexão |
| `agentes` / `usar <nome>` / `desconectar <nome>` | lista, seleciona e fecha agentes |
| `todos info \| exec <cmd> \| ps [filtro]` | roda em todos os agentes ao mesmo tempo |
| `sair` | encerra todas as conexões |

Em `get`, `put` e `ls`, os caminhos do Windows podem ser escritos como são
(`C:\Users\ana\a.txt`). Use aspas quando houver espaços (`get "C:\minha pasta\a.txt"`).

## Configuração

Tudo é opcional. Sem `config.json`, valem os padrões. Para personalizar, copie o modelo:

```bash
cp config.example.json config.json
```

O `config.json` também está no `.gitignore`. A ordem de prioridade é: padrões, depois o arquivo,
depois as opções da linha de comando. O segredo **nunca** fica no arquivo. Campos principais:

| Campo | Padrão | Significado |
|---|---|---|
| `agente.porta` | 5055 | porta em que o agente escuta |
| `agente.raiz` | nenhuma | restringe listar e transferir arquivos a uma pasta |
| `agente.arquivo_log` | `logs/agente.log` | log do agente |
| `agente.exec_timeout_padrao` / `exec_timeout_max` | 30 s / 300 s | prazo de um `exec` |
| `agente.workers_sessao` / `fila_max` | 4 / 64 | comandos simultâneos e fila de espera |
| `controlador.host` / `porta` | `127.0.0.1` / 5055 | agente a que se conectar |
| `controlador.agentes` | `[]` | lista de agentes (`"host"` ou `"host:porta"`) conectados ao iniciar |
| `controlador.fingerprint_agente` | nenhuma | impressão digital esperada, sem perguntar |
| `controlador.pasta_downloads` | `.` | destino padrão do `get` |

Todos os campos, com limites e validação, estão em `src/shared/config.py` e em
`config.example.json`.

## Regras de transparência

A Seção 3 do enunciado é condição de aprovação. Como cada regra é cumprida:

| Regra | Como é cumprida |
|---|---|
| Indicador visível | janela permanente, sempre acima das outras, que não pode ser minimizada; durante o controle fica vermelha, com o endereço do controlador; sem tela, o agente não inicia |
| Início manual | o agente só roda se alguém o iniciar; não há instalação, serviço, tarefa agendada nem entrada de inicialização |
| Desligamento local | quatro caminhos para encerrar (tabela acima), que também matam os comandos em andamento |
| Log | toda conexão, autenticação, comando e recusa vai para `logs/agente.log` e `logs/controlador.log`, com data, hora e origem |
| Texto digitado | registrado só como **quantidade de caracteres**, nunca o conteúdo |
| Autenticação | o agente recusa qualquer comando antes de o controlador provar que conhece o segredo (desafio e resposta com HMAC) |
| Cifragem | só TLS 1.3, sem modo de texto claro |
| Um controlador por vez | um segundo controlador é recusado enquanto há sessão ativa |

A ferramenta **não** esconde janela, processo ou tráfego, não se instala para sobreviver a
reinicializações, não se copia, não se disfarça e não coleta credenciais.

Limite honesto: o `exec` executa qualquer comando com as permissões de quem iniciou o agente, e a
recusa do `kill` ao próprio agente evita acidentes, mas não é barreira de segurança. Por isso o
agente deve rodar como usuário comum, nunca como administrador.

## Testes

Os testes usam `unittest`, não dependem de tela, de mouse real nem da internet:

```powershell
$env:PYTHONPATH = "src"; .venv\Scripts\python.exe -m unittest discover -s tests
```

```bash
PYTHONPATH=src .venv/bin/python -m unittest discover -s tests
```

A suíte leva alguns minutos. No Windows 11 ela tem 408 testes, e 8 são pulados (os que
dependem de recursos de outro sistema). Para rodar um módulo só,
acrescente o nome depois do `-s tests`, por exemplo `-p "test_processos.py"`.

## Estrutura do projeto

```
src/
  agent/        o agente: servidor, sessão, tratadores e janela do indicador
    handlers/   EXEC, SYSINFO, LS/GET/PUT, mouse e teclado, PS e KILL, SCREENSHOT
    so/         parte que depende do sistema operacional (injeção de entrada, captura de tela, atalho global)
    ui/         janela do indicador visível e kill switch
  controller/   o controlador: conexão, console de texto, gerenciador de agentes
    ui/         interface gráfica (PySide6) e suas abas
  shared/       o que os dois lados usam: protocolo, framing, TLS, autenticação, config, log
tests/          testes automáticos
iniciar_*.bat / iniciar_*.command   scripts de início (Windows / macOS)
DIVIDA_TECNICA.md                   itens conhecidos para depois
```

## Requisitos do enunciado

| Requisito | Situação |
|---|---|
| RF1 Conexão e sessão | feito (TCP, autenticação, TLS 1.3) |
| RF2 Execução de comando | feito (`exec`) |
| RF3 Informações do sistema | feito (`info`) |
| RF4 Listar arquivos | feito (`ls`) |
| RF5 Transferência | feito (`get` e `put`, com SHA-256 e blocos) |
| RF6 a RF8 Mouse e teclado | feito (`mouse`, `click`, `scroll`, `digitar`, `combo`) |
| RF9 Captura de tela | feito (`tela`, e **Atualizar** na aba Tela remota) |
| RF10 Tela contínua | feito como pedidos repetidos (modo **Ao vivo**, cerca de 1 quadro por segundo) |
| RF11 Lista de processos | feito (`ps` e `kill`) |
| RF12 Múltiplos agentes | feito (console e interface gráfica) |
| Concorrência e robustez | feito: threads e filas no agente, mensagem malformada derruba só a própria conexão |

## Limitações conhecidas

- **Tela ao vivo por pedidos repetidos**: não há fluxo de vídeo; o modo **Ao vivo** pede um
  quadro JPEG (até 960 px de largura) assim que o anterior chega. Só funciona com o indicador
  visível, lê o monitor inteiro e nunca grava a imagem em disco no agente.
- **Acentos no `exec` do Windows**: a saída é lida como UTF-8 ou como a codificação do prompt
  (OEM). Um programa que escreva em outra codificação pode aparecer com acentos trocados.
- **`ps` demora alguns segundos** no Windows com centenas de processos abertos, e o campo
  `estado` vem vazio.
- **macOS e Linux**: não verificados nesta versão. No macOS o controle de mouse e teclado exige
  conceder **Acessibilidade** ao Terminal ou ao Python. Lá, copiar, colar e selecionar tudo usam
  Command: a aba **Tela remota** troca sozinha os botões para `cmd+c`, `cmd+v` e `cmd+a`, e no
  console vale `combo cmd c`. A porta 5000 costuma estar ocupada pelo
  AirPlay (por isso o padrão é 5055).

## Outros documentos

- [`DIVIDA_TECNICA.md`](DIVIDA_TECNICA.md): evoluções planejadas (por exemplo, terminal
  interativo).
- [`docs/PROTOCOLO.md`](docs/PROTOCOLO.md): especificação do protocolo (ações, mensagens e
  handshake).
- [`docs/RELATORIO_TECNICO.md`](docs/RELATORIO_TECNICO.md): relatório técnico (arquitetura,
  decisões de projeto, ligação com conceitos de SO e análise ética/legal).
- [`docs/ROTEIRO_DE_TESTE.md`](docs/ROTEIRO_DE_TESTE.md): roteiro usado na demonstração.
- Enunciado: `Trabalho_Final_Administracao_Remota_Sockets.pdf`.

## Notas da equipe

Anotações de desenvolvimento que já estavam neste arquivo:

- Keys para o json: `id` (identificador único do comando, uuid), `type` (literal `EXEC`), `ação`
  (ação a ser executada pelo agente), `args` (argumentos da ação) e `timestamp` (data e hora da
  execução).
- Quando for necessário criar uma `Queue`, instancie-a junto ao arquivo que a usará para inserir
  dados.
