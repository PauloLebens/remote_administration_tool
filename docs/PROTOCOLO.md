# Especificação do protocolo

Protocolo entre o **controlador** (cliente, máquina do operador) e o **agente** (servidor, máquina
controlada) da ferramenta de administração remota.

## Sumário

1. [Visão geral](#1-visão-geral)
2. [Enquadramento (framing)](#2-enquadramento-framing)
3. [Envelope das mensagens](#3-envelope-das-mensagens)
4. [Conexão e handshake](#4-conexão-e-handshake)
5. [Execução, ordem das respostas e limites](#5-execução-ordem-das-respostas-e-limites)
6. [Ações](#6-ações)
7. [Erros](#7-erros)
8. [Encerramento da sessão](#8-encerramento-da-sessão)
9. [Segurança](#9-segurança)

## 1. Visão geral

| Camada | Escolha |
|---|---|
| Transporte | TCP, porta padrão **5055** (configurável) |
| Cifragem | **TLS 1.3** obrigatório; não existe modo em texto claro |
| Enquadramento | 4 bytes com o tamanho (big-endian) seguidos do corpo |
| Corpo | objeto JSON em UTF-8 |
| Modelo | comando e resposta, correlacionados por `id`; o agente também envia eventos |
| Sessão | uma conexão TCP por sessão; o agente atende **um controlador por vez** |

O agente escuta e o controlador conecta. Binários (blocos de arquivo) vão em base64 dentro do
JSON.

As constantes ficam em `src/shared/protocol.py`, usado pelos dois lados:

| Constante | Valor | Uso |
|---|---|---|
| `HEADER_SIZE` | 4 bytes | cabeçalho com o tamanho do corpo |
| `MAX_MESSAGE_SIZE` | 16 MiB | maior corpo aceito |
| `CHUNK_SIZE` | 64 KiB | maior bloco de arquivo (antes do base64) |
| `DEFAULT_PORT` | 5055 | porta padrão |

A porta 5000, citada como exemplo no enunciado, não é o padrão porque o macOS a usa no receptor
AirPlay.

## 2. Enquadramento (framing)

O TCP entrega um fluxo de bytes, sem fronteiras entre mensagens. Cada mensagem é delimitada pelo
próprio tamanho:

```
+---------------------------+----------------------------------+
| N: 4 bytes, sem sinal,    | corpo: N bytes, JSON em UTF-8    |
| big-endian                |                                  |
+---------------------------+----------------------------------+
```

Exemplo: um corpo de 100 bytes é precedido por `00 00 00 64`.

```
00 00 00 64 {"id": "1", "tipo": "comando", "acao": "ECHO", "args": {}, "timestamp": "2026-12-04T12:00:00+00:00"}
```

Regras do receptor:

- ler exatamente 4 bytes e depois exatamente N bytes, juntando os pedaços que o TCP entregar;
- **N = 0 ou N > 16 MiB é recusado antes de ler o corpo**, para um cabeçalho forjado não fazer o
  receptor alocar memória sem limite;
- conexão fechada **entre** mensagens é um encerramento normal; fechada **no meio** de uma
  mensagem é erro;
- corpo que não seja UTF-8 ou JSON válido é erro de protocolo, e a conexão é encerrada.

Várias threads podem escrever no mesmo socket. Toda escrita passa por um único lock, para dois
quadros nunca se misturarem.

## 3. Envelope das mensagens

| Campo | Tipo | Presença | Descrição |
|---|---|---|---|
| `id` | texto não vazio | sempre | UUID do comando; a resposta repete o mesmo valor |
| `tipo` | texto | sempre | `comando`, `resposta` ou `evento` |
| `acao` | texto não vazio | sempre | nome da ação |
| `args` | objeto | comandos e eventos | argumentos da ação; omitido equivale a `{}` |
| `status` | texto | respostas | `ok` ou `erro` |
| `resultado` | qualquer | respostas `ok` | retorno da ação |
| `erro` | texto | respostas `erro` | motivo, legível |
| `timestamp` | texto | sempre | data e hora UTC em ISO-8601; informativo |

Comando:

```json
{"id": "80c783bd-2266-407a-af1d-29544ae49c83", "tipo": "comando", "acao": "EXEC",
 "args": {"cmd": "echo ola"}, "timestamp": "2026-12-04T17:25:46.196508+00:00"}
```

Resposta com sucesso:

```json
{"id": "80c783bd-2266-407a-af1d-29544ae49c83", "tipo": "resposta", "acao": "EXEC",
 "status": "ok",
 "resultado": {"stdout": "ola\r\n", "stderr": "", "codigo": 0,
               "expirou": false, "truncado": false, "tempo_s": 0.04},
 "timestamp": "2026-12-04T17:25:46.241000+00:00"}
```

Resposta com erro:

```json
{"id": "dc4a7ea1-df66-49c5-ac05-53bcd021e751", "tipo": "resposta", "acao": "LS",
 "status": "erro", "erro": "PermissionError: caminho fora da raiz permitida neste agente",
 "timestamp": "2026-12-04T17:25:46.300000+00:00"}
```

Nos exemplos seguintes aparecem só `args` e `resultado`.

## 4. Conexão e handshake

```mermaid
sequenceDiagram
    participant C as Controlador
    participant A as Agente
    C->>A: conexão TCP
    C->>A: handshake TLS 1.3
    A-->>C: certificado do agente
    Note over C: confere a impressão digital (SHA-256)
    A->>C: evento DESAFIO {nonce}
    C->>A: comando AUTH {prova = HMAC-SHA256(segredo, nonce)}
    alt prova correta
        A->>C: resposta ok {autenticado: true}
        Note over A: mostra o indicador visível com o endereço do controlador
        C->>A: comandos
        A->>C: respostas
    else prova errada
        A->>C: resposta erro "credenciais inválidas"
        Note over A: registra no log e fecha a conexão
    end
```

### 4.1 TLS e identidade do agente

1. Na primeira execução o agente gera um certificado autoassinado (ECDSA P-256).
2. Não há autoridade certificadora. O controlador identifica o agente pela **impressão digital**
   do certificado: SHA-256 do certificado em DER, no formato `SHA256:AB:CD:...` (32 bytes).
3. A conferência acontece **logo depois do TLS e antes da autenticação**. Há duas formas:
   - impressão digital informada de antemão (`--fingerprint` ou `fingerprint_agente`): qualquer
     outra é recusada;
   - lista de agentes conhecidos (`agentes_conhecidos.json`, por `host:porta`): no primeiro
     contato o operador compara com a janela do agente e confirma; se mudar depois, a conexão é
     recusada **sem perguntar**.

Enquanto o operador compara, o prazo de autenticação do agente (10 s) está correndo. Se ele
vencer durante a conferência, o controlador abre uma segunda conexão, uma única vez; a identidade
já aceita não é perguntada de novo.

### 4.2 Autenticação por desafio e resposta

O agente envia o primeiro quadro:

```json
{"tipo": "evento", "acao": "DESAFIO", "args": {"nonce": "9c1d7a588d8815118403b5e9576ff329"}}
```

- `nonce`: 128 bits aleatórios em hexadecimal, novos a cada conexão.
- `prova`: HMAC-SHA256 em hexadecimal minúsculo (64 caracteres). A chave é o segredo em UTF-8 e a
  mensagem é o **texto** do nonce em UTF-8 (não os bytes que ele representa).

Vetor de exemplo (segredo fictício):

| | |
|---|---|
| segredo | `segredo-de-exemplo` |
| nonce | `00112233445566778899aabbccddeeff` |
| prova | `0c397edf67842517fa246a3b7761d427b1da519723016d037a23317ed6cb4421` |

```json
{"tipo": "comando", "acao": "AUTH", "args": {"prova": "0c397edf...6cb4421"}}
{"tipo": "resposta", "acao": "AUTH", "status": "ok", "resultado": {"autenticado": true}}
```

O segredo tem no mínimo 8 caracteres, nunca trafega e nunca fica no arquivo de configuração.

Falhas, todas seguidas do fechamento da conexão e registradas no log do agente:

| Situação | O que o agente envia |
|---|---|
| prova errada | resposta `erro`: `credenciais inválidas` |
| qualquer outro comando antes do `AUTH` | resposta `erro`: `autenticação necessária` |
| handshake TLS ou autenticação não concluídos no prazo (`auth_timeout`, 10 s) | nada; fecha |

Nenhuma ação é executada antes da autenticação.

### 4.3 Agente ocupado

Se já há uma sessão, a nova conexão completa o TLS, espera até 2 s pela vaga e então recebe, no
lugar do `DESAFIO`:

```json
{"tipo": "evento", "acao": "BYE",
 "args": {"motivo": "ocupado: o agente já atende outro controlador"}}
```

O motivo não revela quem está conectado, porque o destinatário ainda não se autenticou (o
endereço vai só para o log do agente). Há no máximo 8 conexões esperando uma vaga; acima disso a
conexão é fechada de imediato.

## 5. Execução, ordem das respostas e limites

Depois da autenticação, o controlador pode enviar vários comandos sem esperar as respostas.

| Ações | Onde rodam no agente | Ordem |
|---|---|---|
| `ECHO`, `BYE` | na própria thread de leitura | imediata |
| `MOUSE_MOVE`, `MOUSE_CLICK`, `MOUSE_SCROLL`, `KEY` | uma fila com **1** thread | na ordem de chegada |
| demais | uma fila com `workers_sessao` threads (padrão 4) | sem garantia |

Consequências:

- **as respostas podem chegar fora de ordem**: o controlador as associa aos comandos pelo `id`;
- um comando demorado não impede os outros;
- cada fila comporta `fila_max` pedidos em espera (padrão 64). Acima disso o agente responde na
  hora com `agente ocupado: muitas requisições pendentes` (contrapressão);
- não há prazo de inatividade depois da autenticação.

Prazos do lado do controlador (configuráveis): conexão 5 s, requisição 30 s, `EXEC` 330 s.

## 6. Ações

| Ação | Enviada por | Requisito | Resumo |
|---|---|---|---|
| `DESAFIO` | agente (evento) | RF1 | nonce da autenticação |
| `AUTH` | controlador | RF1 | prova do segredo |
| `ECHO` | controlador | RF1 | teste de ida e volta |
| `EXEC` | controlador | RF2 | executa um comando de shell |
| `SYSINFO` | controlador | RF3 | informações do sistema |
| `LS` | controlador | RF4 | lista um diretório ou mostra atributos |
| `GET` | controlador | RF5 | baixa um bloco de arquivo |
| `PUT` | controlador | RF5 | envia um bloco de arquivo |
| `MOUSE_MOVE` | controlador | RF6 | move o cursor |
| `MOUSE_CLICK` | controlador | RF7 | clica |
| `MOUSE_SCROLL` | controlador | RF7 | rola a roda |
| `KEY` | controlador | RF8 | digita texto ou combinação |
| `PS` | controlador | RF11 | lista processos |
| `KILL` | controlador | RF11 | encerra um processo |
| `BYE` | os dois | RF1 | encerra a sessão (controlador) ou recusa a conexão (agente) |
| `SCREENSHOT` | controlador | RF9, RF10 | captura a tela e devolve um JPEG |

Argumentos são conferidos no agente (tipo e faixa). Números inteiros não aceitam booleano, texto
nem fração.

### 6.1 ECHO

| `args` | `resultado` |
|---|---|
| qualquer objeto | `{"eco": <os mesmos args>}` |

### 6.2 EXEC

Argumentos:

| Campo | Tipo | Obrigatório | Descrição |
|---|---|---|---|
| `cmd` | texto não vazio | sim | linha de comando, interpretada pelo shell do agente (`cmd.exe` no Windows, `/bin/sh` nos demais) |
| `timeout` | número > 0 (segundos) | não | padrão 30; valores acima do teto (300) são reduzidos ao teto |

Resultado:

| Campo | Descrição |
|---|---|
| `stdout`, `stderr` | saída e erro; até 1 MiB cada (configurável) |
| `codigo` | código de saída (no POSIX, negativo se morto por sinal) |
| `expirou` | `true` se passou do prazo; o comando e os filhos são encerrados |
| `truncado` | `true` se alguma saída passou do limite |
| `tempo_s` | duração em segundos |

A entrada padrão do comando fica fechada. A saída é lida como UTF-8 e, se não for, com a
codificação do console (OEM no Windows; a local nos demais). No Windows o agente define
`PYTHONIOENCODING=utf-8` para os comandos, se ninguém a tiver definido. Se a sessão termina, os comandos em andamento são encerrados com os filhos.

Um código de saída diferente de zero **não** é erro de protocolo: a resposta é `ok`.

### 6.3 SYSINFO

Sem argumentos. Exemplo de resultado (valores fictícios):

```json
{"so": {"sistema": "Windows", "release": "11", "versao": "10.0.22621", "arquitetura": "AMD64"},
 "usuario": "aluno", "hostname": "LAB-PC01", "python": "3.14.10", "uptime_s": 16833,
 "cpu": {"nucleos_logicos": 8, "nucleos_fisicos": 4, "uso_percentual": 12.3},
 "memoria": {"total": 17053523968, "disponivel": 8739581952, "usada": 8313942016,
             "percentual": 48.8},
 "discos": [{"ponto": "C:\\", "dispositivo": "C:\\", "sistema_arquivos": "NTFS",
             "total": 479980417024, "usado": 402507546624, "livre": 77472870400,
             "percentual": 83.9}]}
```

Tamanhos em bytes.

### 6.4 Caminhos (LS, GET, PUT)

`caminho` é um texto não vazio. `~` é expandido; caminho relativo parte da pasta `raiz` do agente
ou, sem ela, do diretório atual dele. `..` e links simbólicos são resolvidos antes da checagem.
Com `raiz` configurada, sair dela resulta em `PermissionError`. A `raiz` **não** restringe o
`EXEC`.

### 6.5 LS

| `args` | Padrão |
|---|---|
| `caminho` | `"."` |

Resultado:

```json
{"caminho": "C:\\lab", "pai": null, "e_diretorio": true, "truncado": false,
 "entradas": [{"nome": "ola.txt", "tipo": "arquivo", "tamanho": 11,
               "modificado": "2026-12-04T17:25:46.005529+00:00",
               "permissoes": "-rw-rw-rw-"}]}
```

- `tipo`: `dir`, `arquivo`, `link` (com `link_para`), `outro` ou `desconhecido` (com `erro`,
  quando os atributos não puderam ser lidos).
- `pai`: diretório acima, ou `null` no topo ou na `raiz`.
- Diretórios vêm primeiro, depois ordem alfabética. Acima de 5000 entradas (configurável) a lista
  é cortada e `truncado` vem `true`.
- Se `caminho` é um arquivo, `e_diretorio` é `false` e `entradas` traz só ele.

### 6.6 Transferência de arquivos (GET e PUT)

Os arquivos vão em **blocos independentes** de até 64 KiB, cada um um comando com seu `offset`. O
agente não guarda estado de transferência entre mensagens. A integridade é verificada pelo
**SHA-256 do arquivo inteiro**, e quem grava usa um arquivo `<destino>.parte`, renomeado só
depois de o hash conferir. Assim um arquivo incompleto ou corrompido nunca aparece com o nome
verdadeiro.

#### GET

| Campo | Padrão | Descrição |
|---|---|---|
| `caminho` | obrigatório | arquivo regular |
| `offset` | 0 | posição inicial, de 0 ao tamanho do arquivo |
| `tamanho` | 65536 | bytes pedidos; o agente limita a 64 KiB |
| `sha256` | `false` | `true` para receber o hash do arquivo inteiro |

```json
{"caminho": "C:\\lab\\ola.txt", "offset": 0, "tamanho": 11, "total": 11,
 "dados": "b2xhIG11bmRvDQo=", "eof": true,
 "sha256": "8190c6d43f957fbc8edfcf4cfe514be65bff12c415ad7a76ff45d7773865d38c"}
```

O controlador pede o hash no primeiro bloco, avança o `offset` até `eof`, e confere tamanho e
hash antes de renomear.

#### PUT

| Campo | Padrão | Descrição |
|---|---|---|
| `caminho` | obrigatório | destino; a pasta precisa existir |
| `offset` | 0 | 0 recomeça; depois, igual ao total já recebido |
| `dados` | `""` | bloco em base64, até 64 KiB decodificado |
| `final` | `false` | marca o último bloco |
| `sha256` | — | obrigatório no bloco final (64 hexadecimais) |
| `sobrescrever` | `false` | permite substituir um arquivo existente |

- Bloco comum: `{"recebido": <bytes acumulados>}`.
- Bloco final: `{"caminho": ..., "tamanho": ..., "sha256": ...}`. Se o hash não conferir, a parte
  é apagada e vem o erro `integridade: sha256 não confere`.
- `offset` diferente do que o agente tem é recusado, sem buracos nem sobreposição.
- Dois blocos gravando o mesmo destino ao mesmo tempo: o segundo é recusado.

O formato permite retomar uma transferência pelo `offset`, mas o controlador atual recomeça do
início.

```mermaid
sequenceDiagram
    participant C as Controlador
    participant A as Agente
    C->>A: PUT {offset: 0, dados, final: false}
    A->>C: {recebido: 65536}
    C->>A: PUT {offset: 65536, dados, final: true, sha256}
    Note over A: confere o hash e renomeia .parte
    A->>C: {caminho, tamanho, sha256}
```

### 6.7 Mouse e teclado

Só existem se o agente tem o indicador visível e o sistema permite injetar entrada. Caso
contrário a resposta é `ação desconhecida`.

| Ação | `args` | `resultado` |
|---|---|---|
| `MOUSE_MOVE` | `x`, `y` inteiros; `abs` booleano (padrão `true`). Absoluto: -32768 a 32767. Relativo: -10000 a 10000 | `{"x", "y", "abs"}` com a posição final |
| `MOUSE_CLICK` | `botao`: `esq` (padrão), `dir` ou `meio`; `duplo` (padrão `false`) | `{"botao", "duplo"}` |
| `MOUSE_SCROLL` | `dy`, `dx` de -1000 a 1000, ao menos um diferente de zero; `dy` > 0 rola para cima | `{"dx", "dy"}` |
| `KEY` | **exatamente um** entre `texto` (1 a 1000 caracteres imprimíveis, `\n` e `\t`) e `combo` (lista de 1 a 5 teclas) | `{"digitados": n}` ou `{"combo": [...]}` |

Teclas nomeadas: `ctrl`, `alt`, `shift`, `cmd`, `win`, `super`, `meta`, `enter`, `esc`, `tab`,
`space`, `backspace`, `delete`, `up`, `down`, `left`, `right`, `home`, `end`, `pageup`,
`pagedown`, `f1` a `f12`. Além delas, qualquer caractere único.

No log do agente, o `texto` aparece só como quantidade de caracteres.

### 6.8 PS

| Campo | Padrão | Descrição |
|---|---|---|
| `filtro` | `""` | trecho procurado no nome ou no usuário, sem diferenciar maiúsculas |
| `limite` | 1000 | 1 a 5000 |

```json
{"processos": [{"pid": 9276, "ppid": 8504, "nome": "python.exe", "usuario": "LAB-PC01\\aluno",
                "cpu_percentual": 62.4, "memoria_rss": 43036672, "estado": null,
                "criado_em": "2026-12-04T17:25:43.914817+00:00"}],
 "total": 2, "truncado": true, "pid_agente": 9276}
```

- Ordenados por uso de CPU, medido entre duas amostras separadas por 0,2 s; o valor é por núcleo
  e pode passar de 100.
- `total` conta os que passaram no filtro; `truncado` indica corte pelo `limite`.
- Campos sem permissão de leitura vêm `null`. No Windows, `estado` é sempre `null` e o processo
  ocioso (PID 0) é omitido.

### 6.9 KILL

| Campo | Padrão | Descrição |
|---|---|---|
| `pid` | obrigatório | 1 a 2147483647 |
| `forcar` | `false` | `true` mata na hora (`SIGKILL`); `false` pede o encerramento (`SIGTERM`) |

Resultado: `{"pid", "nome", "encerrado", "forcado"}`. `encerrado: false` significa que o
processo não saiu em 3 s. No Windows as duas formas usam `TerminateProcess`.

São recusados os PIDs 0, 1 e 4, o próprio agente e os processos que o iniciaram. A recusa evita
acidentes; não é uma barreira de segurança, já que o `EXEC` roda comandos livremente.

### 6.10 SCREENSHOT

Só existe se o agente tem o indicador visível e há tela para ler. Caso contrário a resposta é
`ação desconhecida`.

Argumentos (todos opcionais, conferidos antes de capturar):

| Campo | Tipo | Faixa | Padrão | Descrição |
|---|---|---|---|---|
| `monitor` | inteiro | 1 a 16 | 1 | monitor a capturar (1 é o principal) |
| `largura_max` | inteiro | 160 a 3840 | 1280 | a imagem só é reduzida até essa largura, nunca ampliada |
| `qualidade` | inteiro | 10 a 95 | 60 | qualidade do JPEG |

Resultado:

| Campo | Descrição |
|---|---|
| `formato` | sempre `"jpeg"` |
| `largura`, `altura` | tamanho da imagem enviada |
| `largura_original`, `altura_original` | tamanho real do monitor |
| `monitor` | monitor capturado |
| `dados` | o JPEG em base64 |

Um monitor que não existe vira resposta de erro e a sessão continua. A imagem **não é gravada em
disco** no agente, e cada pedido aparece no log (`SCREENSHOT`, com os argumentos). O "ao vivo"
(RF10) é o controlador repetindo o pedido, sempre um de cada vez; não há fluxo de vídeo.
A resposta cabe com folga no limite de 16 MiB.

### 6.11 BYE

Enviado pelo controlador, sem argumentos. Resposta `{"encerrando": true}`, e o agente fecha a
sessão. Enviado pelo agente, é o evento de recusa da [seção 4.3](#43-agente-ocupado).

## 7. Erros

Um erro em um comando vira uma resposta `status: "erro"` e **a sessão continua**.

| Origem | Formato de `erro` | Exemplo |
|---|---|---|
| argumento inválido ou falha esperada | `Tipo: mensagem` | `ValueError: 'cmd' deve ser um texto não vazio` |
| sistema de arquivos | `Tipo: mensagem` | `FileExistsError: novo.txt já existe (envie sobrescrever=true)` |
| ação sem tratador | texto | `ação desconhecida: KEY` (ex.: agente sem indicador visível) |
| mensagem que não é `comando` | texto | `o agente só aceita mensagens do tipo 'comando'` |
| fila cheia | texto | `agente ocupado: muitas requisições pendentes` |
| resposta maior que 16 MiB | texto | `mensagem de N bytes excede o limite de 16777216` |

Já uma **violação do protocolo** (tamanho inválido, corpo que não é JSON em UTF-8, JSON
aninhado demais, número grande demais, texto com substituto Unicode isolado, envelope sem `id`,
`tipo` ou `acao`, `args` que não é objeto) encerra **aquela conexão**, sem resposta. O
agente registra o fato e continua atendendo as próximas.

## 8. Encerramento da sessão

| Quem encerra | Como |
|---|---|
| controlador | comando `BYE`, ou simplesmente fechando a conexão (é o que o console e a interface fazem) |
| pessoa na máquina do agente | kill switch: o agente derruba o socket, encerra os comandos em andamento e o programa |
| rede | a queda é detectada na leitura; o agente encerra os comandos em andamento e volta a aceitar conexões |

Em qualquer caso, os pedidos ainda na fila são descartados e as respostas pendentes não são
enviadas. O indicador visível só informa o fim do controle depois de as filas pararem.

## 9. Segurança

| Ameaça | Proteção |
|---|---|
| escuta na rede | TLS 1.3 |
| agente falso (intermediário) | impressão digital fixada e conferida pelo operador |
| controlador não autorizado | desafio e resposta com segredo compartilhado |
| reenvio de uma autenticação capturada | nonce novo a cada conexão |
| descobrir o segredo pelo tempo de resposta | comparação em tempo constante |
| cabeçalho forjado | limite de tamanho conferido antes da leitura |
| conexão muda ocupando o agente | prazo no TLS e na autenticação |
| esgotamento de memória | limites de mensagem, de saída, de listagem e das filas |

Limitações conhecidas:

- a segurança da **primeira conexão** depende de o operador realmente comparar a impressão
  digital;
- não há limite de tentativas de autenticação por origem; o segredo precisa ser forte;
- não há certificado de cliente (TLS mútuo): o controlador é autenticado só pelo segredo;
- quem tem o segredo controla a máquina com as permissões de quem iniciou o agente.
