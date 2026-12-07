# Roteiro de teste e demonstração

Roteiro para demonstrar a ferramenta em **duas máquinas do grupo ou do laboratório** em até
5 minutos, seguido da lista completa de verificações.

- **Máquina A**: agente (a controlada).
- **Máquina B**: controlador (a do operador).

## 1. Preparação (antes de cronometrar)

| # | Onde | O que fazer |
|---|---|---|
| 1 | A e B | clonar o repositório e rodar `uv sync` |
| 2 | A e B | criar `segredo.local` com o **mesmo** segredo (8 caracteres ou mais); não filmar nem versionar |
| 3 | A | iniciar o agente uma vez, permitir no firewall **só em redes privadas** e anotar o endereço mostrado na janela |
| 4 | B | `Test-NetConnection <ip-de-A> -Port 5055` deve responder `TcpTestSucceeded : True` |
| 5 | B | apagar `agentes_conhecidos.json`, para a demonstração mostrar a conferência da impressão digital |
| 6 | A | encerrar o agente e criar a pasta `C:\demo` com um arquivo `relatorio.txt` |
| 7 | B | deixar à mão um arquivo `enviado.txt` |
| 8 | A | fechar programas e janelas com informação pessoal; a lista de processos e os arquivos aparecem na tela |

Para o item de múltiplos agentes, inicie na própria máquina B um segundo agente em outra porta:

```powershell
$env:PYTHONPATH = "src"; .venv\Scripts\python.exe -m agent.agent --port 5056
```

## 2. Demonstração (até 5 minutos)

| Tempo | Onde | Ação | O que deve aparecer | Mostra |
|---|---|---|---|---|
| 0:00 | A | duplo clique em `iniciar_agente.bat` | janela cinza "Agente aguardando conexão", endereços e impressão digital | início manual, indicador |
| 0:20 | B | duplo clique em `iniciar_controlador_gui.bat`, **+ Novo**, endereço de A, **Conectar** | diálogo com a impressão digital | TLS |
| 0:35 | A e B | comparar as impressões digitais e clicar em **Confiar** | B: agente na lista, selo TLS 1.3. **A: janela vermelha com o endereço de B** | RF1, autenticação, indicador |
| 1:00 | B | aba **Visão geral** | sistema, usuário, CPU, memória e discos de A | RF3 |
| 1:20 | B | aba **Terminal**: `whoami`, depois `ping -n 8 127.0.0.1` e, sem esperar, `echo ola` | `echo` responde antes de o `ping` terminar | RF2, concorrência |
| 1:50 | B | aba **Arquivos**: listar `C:\demo`, **Baixar** `relatorio.txt`, **Enviar arquivo** `enviado.txt` | "concluído (…, SHA-256 conferido)"; o arquivo aparece em A | RF4, RF5 |
| 2:30 | A | abrir o Bloco de Notas e deixá-lo em foco | | |
| 2:35 | B | aba **Tela remota**: **Atualizar**, depois marcar **Ao vivo** | a prévia mostra a tela de A, com a janela vermelha do indicador, e se atualiza | RF9, RF10 |
| 2:50 | B | ainda na aba: **Mover (absoluto)** para cima do Bloco de Notas, **Clicar**, **Digitar** `ola do controlador`, `ctrl+a` | o cursor se move e o texto aparece em A **e na prévia de B** | RF6, RF7, RF8 |
| 3:10 | B | desmarcar **Ao vivo**; aba **Processos**: filtrar `notepad`, selecionar, marcar **Forçar**, **Encerrar processo**, confirmar | o Bloco de Notas fecha em A | RF11 |
| 3:35 | B | **+ Novo**, `127.0.0.1:5056`, conferir e confiar; alternar entre os dois na lista | dois agentes conectados, cada um com seus dados | RF12 |
| 4:00 | B | abrir `iniciar_controlador.bat` apontando para A, com a interface ainda conectada | "conexão recusada pelo agente: ocupado" | um controlador por vez |
| 4:20 | A | abrir `logs\agente.log` | conexões, comandos, a recusa; o texto digitado como `<18 caracteres>` | log, sem coleta do texto |
| 4:40 | A | com outra janela em foco, `Ctrl+Alt+Shift+K` | o agente fecha; B avisa "conexão encerrada" | kill switch |

Plano B se o atalho global falhar: botão **Encerrar sessão e sair** da janela do agente.

Observações para quem apresenta:

- A aba **Processos** leva alguns segundos para listar no Windows.
- O `Mover (absoluto)` usa coordenadas da tela de A; combine antes um ponto sobre o Bloco de
  Notas, por exemplo maximizando-o e usando `x 400, y 400`.
- Na aba **Tela remota**, a prévia atualiza cerca de uma vez por segundo. Se o agente tiver sido
  iniciado sem indicador visível, a prévia avisa que ele não tem captura de tela. Filme também a
  tela de A, para mostrar o indicador vermelho ao mesmo tempo.

## 3. Verificação completa

Marcar cada linha no ensaio. "Console" é o `iniciar_controlador.bat`.

### Funções

| # | Teste (console) | Resultado esperado | OK |
|---|---|---|---|
| F1 | `echo ola` | `{"eco": {"texto": "ola"}}` | ☐ |
| F2 | `info` | host, SO, CPU, memória, discos | ☐ |
| F3 | `exec whoami` | usuário de A e `código de saída: 0` | ☐ |
| F4 | `exec comando_que_nao_existe` | mensagem de erro com acentos corretos e código diferente de 0 | ☐ |
| F5 | `exec ping -n 60 127.0.0.1` | `EXPIROU (comando encerrado)` após 30 s | ☐ |
| F6 | `ls C:/demo` | lista com `relatorio.txt` | ☐ |
| F7 | `get C:\demo\relatorio.txt` | `baixado: … conferido` | ☐ |
| F8 | `put enviado.txt C:/demo/enviado.txt` | `enviado: … conferido` | ☐ |
| F9 | repetir o F8 | erro: o arquivo já existe | ☐ |
| F10 | `get C:/demo/nao_existe.txt` | erro: não encontrado; nenhum arquivo `.parte` sobra em B | ☐ |
| F11 | arquivo de 20 MB ou mais, `put` e `get` | progresso até 100% e mesmo hash (`Get-FileHash`) | ☐ |
| F12 | `ps python` | o agente marcado com `*` | ☐ |
| F13 | abrir o Bloco de Notas em A; `ps notepad`; `kill <pid> forcar`; responder `s` | processo encerrado | ☐ |
| F14 | `kill <pid do agente>` e responder `s` | o agente recusa: "é o próprio agente ou quem o iniciou" | ☐ |
| F14b | `tela`; depois `tela C:/demo/captura.jpg` | `tela salva em …` com o tamanho; abrir o JPEG e conferir que é a tela de A | ☐ |
| F15 | `mouse 400 400`, `mouse rel 50 0`, `click`, `scroll -3` | cursor e rolagem em A | ☐ |
| F16 | `digitar ola` e `combo ctrl a`, com o Bloco de Notas em foco (em um agente macOS, `combo cmd a`) | texto digitado e selecionado | ☐ |
| F17 | `conectar 127.0.0.1 5056`, `agentes`, `todos info`, `usar <nome>`, `desconectar <nome>` | dois agentes, respostas identificadas | ☐ |

### Segurança e transparência

| # | Teste | Resultado esperado | OK |
|---|---|---|---|
| S1 | segredo errado em B | `credenciais inválidas`; recusa no log de A; janela de A não fica vermelha | ☐ |
| S2 | segundo controlador durante uma sessão | recusado como ocupado | ☐ |
| S3 | primeira conexão, responder `n` à impressão digital | conexão não segue | ☐ |
| S3b | primeira conexão, esperar 15 s e responder `s` | o controlador reconecta sozinho | ☐ |
| S4 | em A, apagar `certs/`, reiniciar o agente e reconectar | B recusa: a identidade mudou (depois, apagar `agentes_conhecidos.json`) | ☐ |
| S5 | botão **Encerrar sessão e sair** | agente fecha, B avisa | ☐ |
| S6 | `Ctrl+Shift+K` com a janela do agente em foco | idem | ☐ |
| S7 | `Ctrl+Alt+Shift+K` com outro programa em foco | idem | ☐ |
| S8 | `Ctrl+C` no terminal do agente | idem | ☐ |
| S9 | kill switch durante `exec ping -n 30 127.0.0.1` | `ping` encerrado junto (conferir no Gerenciador de Tarefas) | ☐ |
| S10 | tentar minimizar a janela do agente; abrir outras por cima | não minimiza e fica por cima | ☐ |
| S11 | reiniciar a máquina A | o agente **não** volta sozinho | ☐ |
| S12 | procurar no log de A o texto do F16 | só a quantidade de caracteres | ☐ |
| S13 | iniciar o agente com a janela do indicador impedida (sem ambiente gráfico) | o agente não inicia; sem indicador não existe captura nem entrada | ☐ |
| S14 | procurar no log de A os pedidos `SCREENSHOT` e a pasta de A | cada captura registrada; nenhuma imagem gravada em A | ☐ |

### Robustez

| # | Teste | Resultado esperado | OK |
|---|---|---|---|
| R1 | desligar a rede de B durante a sessão e religar | o agente registra a queda quando o sistema a perceber e aceita nova conexão | ☐ |
| R2 | fechar o controlador no meio de um `put` grande | em A não surge o arquivo final, só o `.parte` | ☐ |
| R3 | iniciar o agente em B na porta 5056 e conectar com o agente de A ainda ativo | os dois funcionam | ☐ |
| R4 | suíte automática em A e em B | veja o README; só as 2 falhas conhecidas | ☐ |

Comando da suíte:

```powershell
$env:PYTHONPATH = "src"; .venv\Scripts\python.exe -m unittest discover -s tests
```

## 4. Registro do ensaio

| Data | Máquinas | Quem | Observações |
|---|---|---|---|
| | | | |
