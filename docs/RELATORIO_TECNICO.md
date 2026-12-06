# Relatório Técnico — Ferramenta de Administração Remota via Sockets TCP/IP

**Instituição:** Universidade Comunitária da Região de Chapecó — UNOCHAPECÓ  
**Disciplina:** Sistemas Operacionais — 4º Semestre  
**Integrantes:** Paulo Lebens, Thais Zanella, João Flores, Wesley Tonelo  
**Ano:** 2026  

---

## Resumo

Este relatório apresenta o projeto, a arquitetura, as decisões técnicas, a ligação com os subsistemas de Sistemas Operacionais e a análise ética, legal e defensiva da **Ferramenta de Administração Remota via Sockets TCP/IP** desenvolvida como trabalho final da disciplina de Sistemas Operacionais. O sistema segue o modelo cliente-servidor — composto por um **Controlador** (cliente TCP com console de texto e interface gráfica em PySide6) e um **Agente** (servidor TCP com indicador visual permanente e *kill switch* local) — operando exclusivamente sobre **TLS 1.3** com verificação de identidade por impressão digital SHA-256 (*Trust On First Use*) e autenticação por desafio-resposta (**HMAC-SHA256**). Foram implementados todos os requisitos obrigatórios (**RF1 a RF8**) e todos os requisitos opcionais (**RF9 — Captura de tela sob demanda**, **RF10 — Tela contínua / modo ao vivo**, **RF11 — Lista e encerramento de processos** e **RF12 — Múltiplos agentes**), em estrita conformidade com as regras de consentimento e transparência da Seção 3 do enunciado.

---

## 1. Introdução e Contexto

Ferramentas de administração remota (*Remote Administration Tools* — RATs) exercitam, em uma única aplicação integrada, os principais subsistemas estudados em Sistemas Operacionais: gerenciamento de processos e *threads*, comunicação entre processos em rede via *sockets* TCP/IP, concorrência e sincronização, sistema de arquivos, subsistema de entrada (mouse e teclado), subsistema de saída/vídeo (captura de tela) e mecanismos de segurança de canal e controle de acesso.

Historicamente, o termo RAT ficou associado a programas como o *Back Orifice* (1998), frequentemente empregados de forma maliciosa por operarem sem consentimento e de maneira oculta. Contudo, o mesmo conjunto de primitivas técnicas — abrir conexões TCP, executar comandos, transferir arquivos, capturar tela e injetar eventos de entrada — fundamenta ferramentas legítimas amplamente utilizadas na indústria e na academia, como **VNC**, **RDP**, **TeamViewer**, **AnyDesk**, **SSH** e **Ansible**.

A fronteira entre uma ferramenta legítima de administração remota e um *malware* não reside nas chamadas de sistema nem na biblioteca de rede, mas em três pilares de projeto:

1. **Consentimento explícito:** o operador da máquina administrada autoriza e inicia manualmente a ferramenta.
2. **Transparência permanente:** enquanto houver sessão ativa, a máquina controlada exibe de forma inequívoca que está sob controle remoto e por qual endereço.
3. **Ausência de ocultação e persistência:** o programa não esconde janelas ou processos, não se instala para sobreviver a reinicializações e oferece desligamento local imediato (*kill switch*).

O projeto desenvolvido posiciona-se integralmente na família legítima — no espírito de um VNC didático — incorporando esses três pilares como invariantes arquiteturais verificados inclusive por testes automatizados.

---

## 2. Arquitetura do Sistema

O sistema é dividido em três camadas de código sob `src/`:

- **`src/agent/` (Agente — servidor TCP):** executa na máquina administrada, escuta em uma porta configurável (padrão `5055`), exige ambiente gráfico para exibir o indicador visível (`JanelaIndicador`), autentica um controlador por vez e despacha comandos para os tratadores dos subsistemas do SO.
- **`src/controller/` (Controlador — cliente TCP):** executa na máquina do operador, gerencia uma ou mais conexões simultâneas (`Gerenciador`), verifica a identidade TLS do agente (`AgentesConhecidos` / `VerificadorFixo`), e oferece duas interfaces: console de texto (`controller.py`) e interface gráfica multiabas em PySide6 (`controller/ui/`).
- **`src/shared/` (Biblioteca compartilhada):** contrato único de protocolo (`protocol.py`), enquadramento TCP (`sender.py`, `receiver.py`), cifragem TLS 1.3 (`tls.py`, `fingerprint.py`), autenticação (`auth.py`), configuração (`config.py`), logging (`log.py`) e detecção de interfaces locais (`rede.py`).

### 2.1 Visão geral da arquitetura

```mermaid
flowchart LR
    subgraph Controlador["Controlador (Máquina do Operador)"]
        CLI["Console CLI (controller.py)"]
        GUI["Interface PySide6 (janela.py + abas)"]
        GER["Gerenciador Multiagente (gerenciador.py)"]
        CONN["Connection (threads leitura/escrita)"]
        CLI --> GER
        GUI --> GER
        GER --> CONN
    end

    subgraph Rede["Canal Seguro"]
        TLS["TCP + TLS 1.3 + Framing 4B + JSON"]
    end

    subgraph Agente["Agente (Máquina Administrada)"]
        IND["Indicador Visível + Kill Switch (indicador.py / atalho.py)"]
        SRV["AgentServer (server.py — 1 sessão ativa)"]
        SES["Session (session.py — filas e workers)"]
        H_EXEC["EXEC (exec_handler.py)"]
        H_SYS["SYSINFO / PS / KILL"]
        H_FS["LS / GET / PUT (files_handler.py)"]
        H_IN["MOUSE_* / KEY (input_handler.py)"]
        H_SCR["SCREENSHOT (screen_handler.py)"]

        SRV --> SES
        SES -. Observador .-> IND
        IND -. stop() .-> SRV
        SES --> H_EXEC
        SES --> H_SYS
        SES --> H_FS
        SES --> H_IN
        SES --> H_SCR
    end

    CONN <--> TLS
    TLS <--> SRV
```

### 2.2 Fluxo de uma sessão

```mermaid
sequenceDiagram
    participant C as Controlador (Cliente)
    participant A as Agente (Servidor)
    participant I as Indicador Visível

    Note over A,I: Início manual na máquina administrada.<br/>Janela cinza mostra IP:porta e fingerprint SHA-256.
    C->>A: TCP connect + Handshake TLS 1.3
    A-->>C: Certificado autoassinado (ECDSA P-256)
    Note over C: Confere fingerprint SHA-256 (TOFU ou --fingerprint).<br/>Se divergir, fecha socket sem enviar dados.
    A->>C: Evento DESAFIO {nonce: 128 bits}
    C->>A: Comando AUTH {prova: HMAC-SHA256(segredo, nonce)}
    alt Prova válida
        A->>C: Resposta OK {autenticado: true}
        A->>I: sessao_iniciada(origem) [síncrono]
        Note over I: Janela fica VERMELHA com aviso obrigatório<br/>e endereço do controlador.
        C->>A: Comandos (EXEC, SYSINFO, LS, GET, PUT, MOUSE_*, KEY, SCREENSHOT, PS, KILL)
        A-->>C: Respostas correlacionadas por id
        C->>A: Comando BYE (ou Kill Switch local no Agente)
        A->>I: sessao_encerrada()
    else Prova inválida ou timeout
        A->>C: Resposta ERRO + fecha conexão
    end
```

### 2.3 Pilha tecnológica escolhida

Optou-se por **Python 3.14** com gerenciamento de dependências via **`uv`**, equilibrando legibilidade de código, portabilidade e acesso direto a bibliotecas consolidadas:

| Camada | Tecnologia / Biblioteca | Justificativa |
|---|---|---|
| Rede e TLS | `socket`, `ssl` (stdlib) + `cryptography` | Controle explícito de *framing* TCP, `SO_EXCLUSIVEADDRUSE`/`SO_REUSEADDR`, geração de certificado ECDSA P-256 e TLS 1.3 obrigatório. |
| Concorrência | `threading`, `queue.Queue` | Controle direto de produtor-consumidor, travas (`Lock`), semáforos (`BoundedSemaphore`) e *threads* `daemon` para não travar o *kill switch*. |
| Interface gráfica | `PySide6` (Qt 6) | Janela de indicador sempre no topo e não minimizável no agente; interface rica com abas e lista multiagente no controlador. |
| Sistema e processos | `psutil`, `subprocess` | Acesso portável a CPU, memória, discos, processos e encerramento de árvores de processos. |
| Entrada (RF6–RF8) | `pynput` + Quartz (atalho macOS) | Injeção de mouse/teclado via APIs públicas do SO (`SendInput` no Windows, XTest no Linux, CoreGraphics no macOS). |
| Tela (RF9) | `mss` + `Pillow` | Captura rápida de *framebuffer* (GDI/X11/CoreGraphics) com compressão JPEG/PNG configurável. |

---

## 3. Decisões de Projeto e Protocolo de Comunicação

A especificação detalhada de todas as mensagens encontra-se em `docs/PROTOCOLO.md`. Esta seção justifica as principais decisões exigidas pela Seção 7 do enunciado.

### 3.1 Enquadramento (*Framing*) e limites

Como o TCP fornece um fluxo contínuo de bytes (*byte stream*), sem preservar fronteiras de mensagens, duas mensagens podem chegar concatenadas em um único `recv()` ou uma mensagem pode chegar fragmentada em vários pacotes. Adotou-se **prefixação de tamanho (*length-prefixing*)**:

```text
[ 4 bytes: inteiro N sem sinal, big-endian (struct "!I") ][ N bytes: corpo JSON UTF-8 ]
```

A função `recv_exact()` (`src/shared/receiver.py`) acumula bytes em laço até completar exatamente `N` bytes. O limite máximo por mensagem foi fixado em **`MAX_MESSAGE_SIZE = 16 MiB`** (`src/shared/protocol.py`), impedindo ataques de exaustão de memória por cabeçalhos forjados. Além disso, `recv_msg()` rejeita `N == 0`, JSON excessivamente aninhado (`RecursionError`), UTF-8 malformado e *surrogates* isolados (`\uD800`–`\uDFFF`).

### 3.2 Formato de serialização: JSON em UTF-8

Optou-se por **JSON em UTF-8** em vez de formatos binários (Protobuf/MessagePack) pelos seguintes motivos:
- legibilidade direta durante depuração, testes e inspeção acadêmica;
- ausência de etapa de compilação de *schemas* externos;
- suporte nativo na biblioteca padrão do Python (`json`).

Dados binários (blocos de arquivos em `GET`/`PUT` e imagens em `SCREENSHOT`) são transportados em **base64 estrito** dentro do JSON. O acréscimo de ~33% no tamanho dos *payloads* binários é aceitável para o escopo didático em rede local e simplifica o contrato único de envelope.

### 3.3 Modelo síncrono × assíncrono e correlação por `id`

Cada mensagem carrega um UUID único no campo `id` e um `tipo` (`comando`, `resposta` ou `evento`). A comunicação no fio é **assíncrona e multiplexada**:

- No **agente** (`src/agent/session.py`), uma única *thread* lê o *socket* e despacha comandos para filas de trabalho concorrentes; várias *threads* podem responder fora de ordem usando o mesmo `id` do comando original, protegidas por um único `threading.Lock` de escrita (`_lock_envio`) para que quadros nunca se misturem no fluxo TCP.
- No **controlador** (`src/controller/connection.py`), uma *thread* dedicada lê continuamente o *socket* e correlaciona cada `resposta` pelo `id` em um dicionário de eventos pendentes (`_pending`), enquanto mensagens do tipo `evento` (como `DESAFIO` ou `BYE` de recusa) seguem para uma fila separada (`incoming`).

Dessa forma, um comando demorado (ex.: `exec ping -n 10 127.0.0.1`) não impede que `info`, `ls` ou `echo` sejam respondidos imediatamente.

### 3.4 Fatiamento de arquivos, integridade e retomada (`GET`/`PUT`)

Arquivos grandes não são carregados inteiros em memória nem enviados em uma única mensagem:
- O protocolo define **`CHUNK_SIZE = 64 KiB`** (antes da codificação base64).
- Cada bloco é um comando independente contendo `offset`, tornando o agente **sem estado** (*stateless*) entre blocos e permitindo retomada controlada.
- **Integridade:** calcula-se o **SHA-256** do arquivo completo em blocos de 1 MiB. No `PUT`, os blocos são gravados em `<destino>.parte`; somente no bloco final, após a validação do SHA-256 com `hmac.compare_digest`, executa-se **`os.replace(parte, destino)`** (operação atômica no sistema de arquivos). Se a conexão cair no meio ou o *hash* divergir, o arquivo de destino nunca aparece corrompido.
- **Captura de tela (`SCREENSHOT`):** limitada a 10 MiB de dados brutos (ajustável via formato `jpeg`/`png` e `qualidade` de 10 a 95), cabendo com folga no teto de 16 MiB após base64.

### 3.5 Tratamento de erros e robustez

Erros são classificados em dois níveis:
1. **Erros de aplicação** (argumento inválido, arquivo inexistente, acesso negado, falha em tratador): convertidos em resposta JSON com `"status": "erro"` e campo `"erro"`, **sem derrubar a sessão**.
2. **Violações de protocolo ou rede** (`ProtocolError`, JSON malformado, tamanho acima do limite, queda de *socket*): registradas no log e derrubam **apenas a conexão infratora**, mantendo o `AgentServer` operacional para futuras sessões legítimas.

### 3.6 Porta padrão e decisões de portabilidade

A porta padrão definida foi **`5055`** (configurável por `--port` ou `config.json`), em vez da porta `5000` citada como exemplo no enunciado, pois o macOS 12+ reserva a porta `5000` para o receptor AirPlay. No Windows, o servidor usa **`SO_EXCLUSIVEADDRUSE`** em vez de `SO_REUSEADDR` (`src/agent/server.py`), impedindo que duas instâncias do agente disputem silenciosamente a mesma porta.

---

## 4. Ligação com Conceitos de Sistemas Operacionais

Cada requisito funcional foi projetado para exercitar diretamente um subsistema clássico de Sistemas Operacionais, conforme a Seção 8 do enunciado:

| Capacidade do projeto | Módulos principais | Subsistema / Conceito de SO | Como é exercitado na implementação |
|---|---|---|---|
| **RF1 — Conexão, *framing* e sessão** | `server.py`, `session.py`, `sender.py`, `receiver.py` | Comunicação em rede e pilha de I/O | *Sockets* TCP (`AF_INET`, `SOCK_STREAM`), *buffering* de fluxo contínuo, `recv_exact`, *timeouts* de *accept* e *handshake*, `shutdown(SHUT_RDWR)` na base do *socket* para evitar vazamento em texto claro ao encerrar TLS. |
| **Concorrência e interface responsiva** | `command_executer_thread.py`, `session.py`, `server.py`, `despachante.py`, `ponte.py` | *Threads*, sincronização e regiões críticas | Padrão produtor-consumidor com `FilaDeTrabalho` limitada (contrapressão); fila de 1 *worker* para entrada (garante ordem de mover → clicar → digitar) e fila de *N workers* para comandos gerais; `Lock` para escrita no *socket* e estado compartilhado; `BoundedSemaphore` limitando conexões pendentes; `Lock` de vaga única garantindo um controlador por vez; despacho de UI na *thread* principal do Qt. |
| **RF2 — Execução de comandos (`EXEC`)** | `exec_handler.py` | Criação e controle de processos | `subprocess.Popen` (`CreateProcess` no Windows / `fork` + `exec` no POSIX), captura simultânea de `stdout` e `stderr` via *pipes* em *threads* separadas (evitando *deadlock* por enchimento de *buffer* de *pipe*), teto de saída de 1 MiB, decodificação UTF-8/OEM no Windows, *timeout* e encerramento da árvore inteira de processos (`taskkill /T /F` no Windows; `os.killpg` no POSIX) tanto por prazo quanto pelo *kill switch*. |
| **RF3 — Informações do sistema (`SYSINFO`)** | `sysinfo_handler.py` | Chamadas de sistema e monitoramento | Coleta somente leitura de SO, usuário, *hostname*, *uptime*, núcleos e taxa de CPU, memória virtual e partições montadas via `psutil` (`/proc` no Linux, APIs Win32 no Windows). |
| **RF4/RF5 — Arquivos (`LS`, `GET`, `PUT`)** | `files_handler.py`, `transfer.py` | Sistema de arquivos e I/O | Travessia com `os.scandir`, leitura de metadados (`stat`, permissões, *timestamps*, *symlinks*), resolução canônica com `Path.resolve()` para barrar *path traversal* (`..` e *symlinks* fora de `--raiz`), escrita incremental com reserva por destino (`_lock_destinos`) e publicação atômica (`os.replace`). |
| **RF6–RF8 — Mouse e teclado** | `input_handler.py`, `entrada.py`, `entrada_pynput.py`, `despachante.py` | Subsistema de entrada | Injeção exclusivamente via APIs públicas de acessibilidade/automação do SO (`SendInput` no Windows, XTest no Linux, CoreGraphics no macOS) encapsuladas em `InputBackend`, despachadas na *thread* principal do Qt para compatibilidade com sistemas gráficos. |
| **RF9/RF10 — Captura de tela (`SCREENSHOT`) e modo ao vivo** | `screen_handler.py`, `captura.py`, `tela.py` | Subsistema de saída / vídeo | Leitura do *framebuffer* do monitor via `mss` (GDI/X11/CoreGraphics) com compressão JPEG/PNG via `Pillow`, exibida sob demanda ou em atualização contínua (*modo ao vivo*) na aba **Tela remota**. |
| **RF11 — Processos (`PS`, `KILL`)** | `process_handler.py` | Gerenciamento de processos e sinais | Enumeração de processos com amostragem dupla de CPU protegida por `_lock_ps`, otimização `ppid_map` no Windows, envio de sinais (`SIGTERM`/`SIGKILL` no POSIX; `TerminateProcess` no Windows) e trava contra encerramento do próprio agente, seus ancestrais e PIDs de sistema (`0`, `1`, `4`). |
| **RF12 — Múltiplos agentes** | `gerenciador.py`, `janela.py` | Multiplexação de I/O e concorrência no cliente | Gerenciamento simultâneo de múltiplas instâncias independentes de `Connection`, execução paralela em lote (`todos info`/`exec`/`ps`) via *threads* e isolamento de falhas por agente. |
| **Segurança do canal** | `tls.py`, `fingerprint.py`, `confianca.py`, `auth.py` | Criptografia e controle de acesso | TLS 1.3 obrigatório (RFC 8446), certificado autoassinado ECDSA P-256 (permissão `0600` na chave privada), fixação de identidade SHA-256 (TOFU) e desafio-resposta HMAC-SHA256 com *nonce* de 128 bits e comparação em tempo constante. |

---

## 5. Atendimento aos Requisitos Funcionais e Não Funcionais

| Código | Requisito | Nível | Status | Evidência no projeto |
|---|---|---|---|---|
| **RF1** | Conexão, autenticação e sessão | Obrigatório | Concluído | `server.py`, `session.py`, `connection.py`, `tls.py`, `auth.py` |
| **RF2** | Execução de comando de shell | Obrigatório | Concluído | `exec_handler.py`, aba **Terminal**, CLI `exec` |
| **RF3** | Informações do sistema | Obrigatório | Concluído | `sysinfo_handler.py`, aba **Visão geral**, CLI `info` |
| **RF4** | Listar e navegar arquivos | Obrigatório | Concluído | `files_handler.py`, aba **Arquivos**, CLI `ls` |
| **RF5** | Transferência de arquivos com integridade | Obrigatório | Concluído | `files_handler.py`, `transfer.py`, SHA-256 + `.parte` |
| **RF6** | Mover o mouse (absoluto e relativo) | Obrigatório | Concluído | `input_handler.py`, aba **Tela remota**, CLI `mouse` |
| **RF7** | Cliques e rolagem | Obrigatório | Concluído | `input_handler.py`, aba **Tela remota**, CLI `click`/`scroll` |
| **RF8** | Injetar teclado (texto e combinações) | Obrigatório | Concluído | `input_handler.py`, aba **Tela remota**, CLI `digitar`/`combo` |
| **RF9** | Captura de tela sob demanda | Opcional | Concluído | `screen_handler.py`, `captura.py`, aba **Tela remota**, CLI `screenshot` |
| **RF10** | Tela contínua (mini-VNC) | Opcional | Concluído | Modo ao vivo na aba **Tela remota** (`tela.py`) |
| **RF11** | Lista e encerramento de processos | Opcional | Concluído | `process_handler.py`, aba **Processos**, CLI `ps`/`kill` |
| **RF12** | Múltiplos agentes simultâneos | Opcional | Concluído | `gerenciador.py`, lista lateral na GUI, CLI `conectar`/`todos` |

---

## 6. Análise Ética, Legal e de Segurança (Seção 3)

### 6.1 Cumprimento das regras invioláveis e salvaguardas arquiteturais

As regras da Seção 3 do enunciado foram tratadas como **invariantes de código** — não apenas como boas práticas de uso:

1. **Ambiente controlado e consentimento explícito:** o agente nunca se propaga pela rede nem se instala automaticamente; exige que alguém na máquina administrada execute o programa, conheça o segredo compartilhado (mínimo de 8 caracteres, jamais versionado no Git nem passado por argumento de linha de comando) e confirme visualmente a impressão digital SHA-256 exibida na janela do agente.
2. **Indicador visível permanente e indispensável:** em `src/agent/agent.py`, se não houver ambiente gráfico (`not app.screens()`), o agente encerra imediatamente e recusa-se a rodar. A janela `JanelaIndicador` (`src/agent/ui/indicador.py`) usa as *flags* `WindowStaysOnTopHint` e `CustomizeWindowHint` sem botão de minimizar. Quando um controlador se autentica, `Session._iniciar_indicador()` aguarda de forma síncrona que a janela fique **vermelha** exibindo exatamente o texto exigido — *"Esta máquina está sob controle remoto — Trabalho de SO"* — junto ao `IP:porta` do controlador. Somente após essa confirmação o primeiro comando é aceito. Além disso, `AgentServer` só registra `MOUSE_*`, `KEY` e `SCREENSHOT` quando há um `observador` ativo.
3. **Início manual e ausência de persistência:** os scripts `iniciar_agente.bat` e `iniciar_agente.command` apenas executam o módulo Python em primeiro plano. O conjunto de testes `tests/test_scripts.py` verifica automaticamente que nenhum script contém comandos de persistência ou ocultação (`schtasks`, `reg add`, `sc create`, `launchctl`, `crontab`, `nohup`, `hidden`, `pythonw`, etc.).
4. **Desligamento local imediato (*kill switch*):** quatro caminhos independentes encerram a sessão, interrompem processos filhos do `EXEC` e fecham o agente:
   - botão **Encerrar sessão e sair** na janela;
   - atalho `Ctrl+Shift+K` com a janela em foco;
   - atalho global `Ctrl+Alt+Shift+K` (`Control+Option+Shift+K` no macOS) mesmo com outra janela em foco;
   - `Ctrl+C` no terminal.
   No atalho global (`src/agent/so/atalho.py`), há testes específicos (`NaoVirouKeyloggerTests`) garantindo que nenhuma tecla é traduzida, armazenada ou registrada em log.
5. **Registro (*log*) auditável sem coleta de credenciais:** todas as conexões, falhas de autenticação, recusas por agente ocupado e comandos recebidos são registrados em `logs/agente.log` e `logs/controlador.log` com data, hora e origem. Para evitar que o log se transforme em um coletor de senhas, `Session._args_para_log()` substitui o conteúdo do campo `texto` da ação `KEY` pela contagem de caracteres (`<N caracteres>`). Da mesma forma, na interface do controlador (`DT-02`), não foi implementado *listener* global de teclado — a entrada só é enviada por ações explícitas nos controles da aba.

### 6.2 Limitações honestas de segurança

Uma análise ética madura exige reconhecer os limites da ferramenta:
- **O agente não é um *sandbox*:** a opção `--raiz` restringe `LS`, `GET` e `PUT` a um diretório específico, mas o `EXEC` executa comandos de shell com os privilégios do usuário que iniciou o agente. Por isso, o agente deve sempre rodar como usuário comum, nunca como administrador/`root`.
- **Segurança da primeira conexão (TOFU):** como o certificado é autoassinado, a primeira conexão depende de o operador conferir de fato a impressão digital SHA-256 na janela do agente (ou fornecê-la previamente com `--fingerprint`).
- **Autenticação por segredo compartilhado:** ainda não há limite progressivo de tentativas (*rate limiting*) por IP nem TLS mútuo com certificado de cliente (itens documentados em `DIVIDA_TECNICA.md` — DT-03).

### 6.3 Enquadramento legal brasileiro

O uso da ferramenta fora do escopo consentido configuraria ilícito penal e civil sob a legislação brasileira:

- **Lei nº 12.737/2012 (Lei Carolina Dieckmann) e Art. 154-A do Código Penal:** tipifica como crime *"invadir dispositivo informático de uso alheio, conectado ou não à rede de computadores, com o fim de obter, adulterar ou destruir dados ou informações sem autorização expressa ou tácita do usuário do dispositivo"*. O elemento normativo decisivo do tipo penal é justamente a **ausência de autorização** e a **violação indevida de mecanismo de segurança**. O requisito de consentimento explícito, o início manual, a autenticação mútua (fingerprint + segredo) e o indicador visível afastam a clandestinidade e delimitam o uso estritamente autorizado.
- **Lei nº 13.709/2018 (Lei Geral de Proteção de Dados — LGPD):** o acesso remoto a arquivos (`LS`/`GET`), processos (`PS`) e capturas de tela (`SCREENSHOT`) envolve potencial tratamento de dados pessoais. O projeto aplica o **princípio da necessidade e minimização** (Art. 6º, III) ao não registrar o conteúdo digitado pelo teclado nos logs, não manter capturas em disco no agente, cifrar todo o tráfego com TLS 1.3 (segurança e prevenção — Art. 6º, VII e VIII) e exigir operação exclusivamente em máquinas do grupo ou laboratório sem dados pessoais de terceiros.

### 6.4 Análise defensiva (*Blue Team*): detecção por antivírus e EDR

Como extensão recomendada na Seção 13 do enunciado, vale analisar como soluções modernas de defesa (antivírus e EDR — *Endpoint Detection and Response*) enxergam esta ferramenta:

| Comportamento observado no agente | Sinal típico para EDR / AV | O que distingue o uso legítimo do abuso |
|---|---|---|
| Abertura de *socket* TCP em escuta (`bind`/`listen`) | Processo Python escutando em porta não padrão (`5055`) | Início manual em sessão interativa de usuário, sem persistência, com janela visível e alerta explícito do firewall. |
| Execução de `cmd.exe`/`sh` com *pipes* redirecionados (`EXEC`) | Árvore de processo suspeita (`python.exe` → `cmd.exe` → utilitários de rede/sistema) | Sessão autenticada e auditada em log local, encerramento imediato da árvore no *kill switch* e ausência de ofuscação de comandos. |
| Injeção de eventos via `SendInput` / XTest (`MOUSE_*`/`KEY`) | Chamadas sintéticas de entrada vindas de processo não assinado | Ocorre apenas com janela vermelha de consentimento em primeiro plano e sem *hook* oculto de captura. |
| Captura de tela via GDI/`mss` (`SCREENSHOT`) | Leitura periódica de *framebuffer* associada a envio de rede | Sob demanda, somente durante sessão visível autenticada, sem exfiltração silenciosa. |
| Escuta global de atalho (`GlobalHotKeys` / `CGEventTap`) | Registro de *hook* de teclado global (heurística clássica de *keylogger*) | Escuta somente leitura voltada exclusivamente à combinação fixa do *kill switch*, sem tradução nem gravação de teclas. |

Essa comparação reforça o aprendizado central da disciplina: em sistemas operacionais, telemetria comportamental e contexto (consentimento, visibilidade, assinatura, ausência de persistência e trilha de auditoria) são o que permitem às equipes de defesa distinguir ferramentas de administração legítimas de artefatos maliciosos.

---

## 7. Testes, Qualidade de Código e Validação

### 7.1 Suíte automatizada de testes

O projeto conta com **391 testes automatizados** (`unittest`) distribuídos em 19 arquivos em `tests/`, cobrindo *framing* TCP fragmentado byte a byte, autenticação HMAC e proteção contra *replay*, TLS 1.3 e recusa de certificados alterados, concorrência e filas limitadas, `EXEC`, `SYSINFO`, `LS`/`GET`/`PUT` com SHA-256, `PS`/`KILL`, mouse e teclado, `SCREENSHOT` (RF9), indicador visível, atalho global, scripts de inicialização (sem persistência/ocultação), gerenciador multiagente (RF12) e todas as abas da interface gráfica em modo *offscreen*.

Na execução no Windows 11 com Python 3.14, todos os testes aplicáveis ao sistema passaram (0 falhas e 0 erros; 7 testes específicos de permissões POSIX/macOS são pulados automaticamente no Windows).

### 7.2 Análise estática de qualidade (`pyscn`)

Aplicou-se a ferramenta de análise estática `pyscn` sobre os 52 módulos de `src/` (431 funções), obtendo **Health Score 84/100 (Grade B)**:
- **Dead Code:** 100/100 (0 ocorrências de código morto);
- **Complexity:** 95/100 (complexidade ciclomática média de 2,7);
- **Duplication:** 95/100 (apenas 2,1% de duplicação);
- **Cohesion (LCOM):** 95/100 (média 1,3);
- **Dependencies:** 85/100 (zero dependências circulares, profundidade máxima 4).

### 7.3 Roteiro de demonstração em duas máquinas

O roteiro completo de ensaio e demonstração ao vivo (até 5 minutos em duas máquinas na rede local) está documentado em `docs/ROTEIRO_DE_TESTE.md`, cobrindo conexão TLS com conferência de impressão digital, indicador vermelho, `SYSINFO`, `EXEC` concorrente, `LS`/`GET`/`PUT` com verificação SHA-256, controle de mouse/teclado e captura de tela, `PS`/`KILL`, múltiplos agentes, recusa de segundo controlador, auditoria do log e acionamento do *kill switch*.

---

## 8. Conclusão e Trabalhos Futuros

O desenvolvimento da ferramenta permitiu integrar, em um sistema funcional e testável, os principais conceitos práticos de Sistemas Operacionais — comunicação via *sockets* TCP, *framing*, concorrência com *threads* e filas limitadas, criação e encerramento de árvores de processos, manipulação segura de sistema de arquivos, APIs de entrada e captura de vídeo, além de segurança de canal com TLS 1.3 e autenticação HMAC.

A construção sob as restrições éticas e legais da Seção 3 demonstrou na prática que transparência, consentimento e auditabilidade podem (e devem) ser incorporados diretamente na arquitetura do software. Como evoluções futuras já mapeadas em `DIVIDA_TECNICA.md`, destacam-se:
- **RF10 (Tela contínua / mini-VNC):** fluxo periódico de quadros comprimidos com envio incremental (*dirty rectangles*) e captura de eventos Qt sobre a área da imagem (DT-02);
- **Terminal interativo via PTY/ConPTY:** preservação de estado (`cd`, variáveis de ambiente) e saída em tempo real (DT-01);
- **Endurecimento de autenticação:** TLS mútuo e limitação progressiva de tentativas de autenticação por origem (DT-03).

---

## 9. Referências

- SILBERSCHATZ, A.; GALVIN, P. B.; GAGNE, G. *Fundamentos de Sistemas Operacionais*. 10. ed. Rio de Janeiro: LTC, 2022.
- TANENBAUM, A. S.; BOS, H. *Sistemas Operacionais Modernos*. 4. ed. São Paulo: Pearson, 2016.
- STEVENS, W. R.; FENNER, B.; RUDOFF, A. M. *Unix Network Programming, Vol. 1: The Sockets Networking API*. 3. ed. Addison-Wesley, 2003.
- BRASIL. *Lei nº 12.737, de 30 de novembro de 2012* (Lei Carolina Dieckmann) e Art. 154-A do Código Penal.
- BRASIL. *Lei nº 13.709, de 14 de agosto de 2018* (Lei Geral de Proteção de Dados Pessoais — LGPD).
- IETF. *RFC 8446 — The Transport Layer Security (TLS) Protocol Version 1.3*. 2018.
- Documentação oficial das APIs e bibliotecas utilizadas: Python (`socket`, `ssl`, `subprocess`, `threading`), Microsoft Win32 `SendInput`, X11 `XTest`, Apple Quartz `CGEventTap`, `PySide6`, `psutil`, `pynput`, `mss`, `Pillow` e `cryptography`.
