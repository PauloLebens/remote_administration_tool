"""Tela remota: a imagem da tela do agente (RF9/RF10) e o painel de mouse e teclado (RF6 a RF8).

A imagem vem por pedidos do operador: um clique em Atualizar, ou, com "Ao vivo", um pedido
novo assim que o anterior termina, no máximo uma vez a cada INTERVALO_AO_VIVO_MS. Nada é
gravado em disco. A entrada é enviada só por ação explícita nos controles desta janela: não
há captura do teclado nem do mouse do operador (ver DT-02). No registro da aba, o texto
digitado aparece só como contagem de caracteres (Seção 3).
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QThreadPool, QTimer, Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit,
    QPushButton, QSizePolicy, QSpinBox, QVBoxLayout,
)

from controller.controller import _resultado, decodificar_captura
from controller.ui.abas.base import Aba, cartao
from controller.ui.estilo import fonte_dados
from shared.protocol import Acao

TEXTO_SEM_IMAGEM = "Clique em Atualizar para ver a tela do agente."
SEM_CAPTURA_NO_AGENTE = "Este agente não tem captura de tela (ele precisa estar com a janela do indicador aberta)."
INTERVALO_AO_VIVO_MS = 700  # cerca de 1,4 quadro por segundo: leve para a rede e para o log
LARGURA_PEDIDA = 960
QUALIDADE_PEDIDA = 55
COMBINACOES = ("ctrl c", "ctrl v", "ctrl a", "alt tab", "enter", "esc", "tab", "win")
LINHAS_DE_ROLAGEM = 3


def teclas_do_botao(combinacao: str, sistema: str | None) -> str:
    """As teclas que o botão realmente envia. No macOS, copiar, colar e selecionar tudo usam
    Command (`cmd`) e não Control; nos demais sistemas o botão envia o que está escrito.
    """
    if sistema == "Darwin" and combinacao in ("ctrl c", "ctrl v", "ctrl a"):
        return combinacao.replace("ctrl", "cmd")
    return combinacao


def descrever_entrada(acao: str, args: dict[str, Any]) -> str:
    """Uma entrada enviada em uma linha, sem revelar o texto digitado."""
    if acao == Acao.KEY:
        if "texto" in args:
            return f"digitar ({len(args['texto'])} caracteres)"
        return "teclas " + "+".join(args["combo"])
    if acao == Acao.MOUSE_MOVE:
        return f"mover {'para' if args['abs'] else 'em'} ({args['x']}, {args['y']})"
    if acao == Acao.MOUSE_CLICK:
        return f"clique {'duplo ' if args['duplo'] else ''}{args['botao']}"
    return f"rolar dy={args['dy']}"


class TelaRemota(Aba):
    """Controles de mouse e teclado do agente selecionado."""

    titulo = "Tela remota"

    def __init__(self, janela) -> None:
        """Monta o aviso, os cartões de mouse e teclado e o registro das entradas."""
        super().__init__(janela)
        # Uma única thread: a ordem importa (mover, depois clicar, depois digitar).
        self._fila = QThreadPool(self)
        self._fila.setMaxThreadCount(1)

        self._pixmap: QPixmap | None = None
        self._pedindo = False  # há um pedido de imagem em andamento
        self._sistemas: dict[str, str] = {}  # nome do agente -> sistema operacional dele
        self._sistema_pedido: set[str] = set()  # agentes cujo sistema já foi pedido
        self._relogio = QTimer(self)
        self._relogio.setInterval(INTERVALO_AO_VIVO_MS)
        self._relogio.timeout.connect(self._quadro_ao_vivo)

        visor, dentro_visor = cartao("Tela do agente")
        self.imagem = QLabel(TEXTO_SEM_IMAGEM, alignment=Qt.AlignmentFlag.AlignCenter)
        self.imagem.setMinimumSize(320, 200)
        self.imagem.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        dentro_visor.addWidget(self.imagem, 1)
        self.botao_atualizar = self._botao("Atualizar", self.atualizar_tela, principal=True)
        self.caixa_ao_vivo = QCheckBox("Ao vivo")
        self.caixa_ao_vivo.toggled.connect(self._alternar_ao_vivo)
        self.acoes.append(self.caixa_ao_vivo)
        self.rotulo_tela = QLabel("", objectName="fraco")
        barra = QHBoxLayout()
        barra.addWidget(self.botao_atualizar)
        barra.addWidget(self.caixa_ao_vivo)
        barra.addWidget(self.rotulo_tela, 1)
        dentro_visor.addLayout(barra)

        mouse, dentro_mouse = cartao("Mouse")
        self.campo_x = QSpinBox(minimum=-32768, maximum=32767, prefix="x ")
        self.campo_y = QSpinBox(minimum=-32768, maximum=32767, prefix="y ")
        posicao = QHBoxLayout()
        posicao.addWidget(self.campo_x)
        posicao.addWidget(self.campo_y)
        dentro_mouse.addLayout(posicao)
        self.botao_absoluto = self._botao("Mover (absoluto)", lambda: self.mover(True))
        self.botao_relativo = self._botao("Mover (relativo)", lambda: self.mover(False))
        movimento = QHBoxLayout()
        movimento.addWidget(self.botao_absoluto)
        movimento.addWidget(self.botao_relativo)
        dentro_mouse.addLayout(movimento)
        self.escolha_botao = QComboBox()
        for rotulo, valor in (("Esquerdo", "esq"), ("Meio", "meio"), ("Direito", "dir")):
            self.escolha_botao.addItem(rotulo, valor)
        self.caixa_duplo = QCheckBox("Duplo")
        self.botao_clicar = self._botao("Clicar", self.clicar, principal=True)
        clique = QHBoxLayout()
        for widget in (self.escolha_botao, self.caixa_duplo, self.botao_clicar):
            clique.addWidget(widget)
        dentro_mouse.addLayout(clique)
        self.botao_subir = self._botao("Rolar ↑", lambda: self.rolar(LINHAS_DE_ROLAGEM))
        self.botao_descer = self._botao("Rolar ↓", lambda: self.rolar(-LINHAS_DE_ROLAGEM))
        rolagem = QHBoxLayout()
        rolagem.addWidget(self.botao_subir)
        rolagem.addWidget(self.botao_descer)
        dentro_mouse.addLayout(rolagem)
        self.rotulo_cursor = QLabel("cursor: ?", objectName="fraco")
        dentro_mouse.addWidget(self.rotulo_cursor)
        dentro_mouse.addStretch()
        self.acoes += [self.campo_x, self.campo_y, self.escolha_botao, self.caixa_duplo]

        teclado, dentro_teclado = cartao("Teclado")
        self.campo_texto = QLineEdit(placeholderText="texto a digitar no agente", maxLength=1000)
        self.campo_texto.returnPressed.connect(self.digitar)
        self.botao_digitar = self._botao("Digitar", self.digitar, principal=True)
        texto = QHBoxLayout()
        texto.addWidget(self.campo_texto, 1)
        texto.addWidget(self.botao_digitar)
        dentro_teclado.addLayout(texto)
        atalhos = QGridLayout()
        self.botoes_combo = {}
        for indice, combinacao in enumerate(COMBINACOES):
            botao = self._botao(
                combinacao.replace(" ", "+"), lambda c=combinacao: self.combinar(self._teclas(c))
            )
            self.botoes_combo[combinacao] = botao
            atalhos.addWidget(botao, indice // 4, indice % 4)
        dentro_teclado.addLayout(atalhos)
        self.campo_combo = QLineEdit(placeholderText="outra combinação, ex.: ctrl shift esc")
        self.campo_combo.returnPressed.connect(self.combinar_digitada)
        self.botao_combo = self._botao("Enviar teclas", self.combinar_digitada)
        outra = QHBoxLayout()
        outra.addWidget(self.campo_combo, 1)
        outra.addWidget(self.botao_combo)
        dentro_teclado.addLayout(outra)
        dentro_teclado.addStretch()
        self.acoes += [self.campo_texto, self.campo_combo]

        enviado, dentro_enviado = cartao("Entrada enviada")
        self.registro = QPlainTextEdit(readOnly=True, maximumBlockCount=500)
        self.registro.setFont(fonte_dados(9))
        dentro_enviado.addWidget(self.registro)

        cartoes = QHBoxLayout()
        cartoes.addWidget(mouse, 1)
        cartoes.addWidget(teclado, 1)
        layout = QVBoxLayout(self)
        layout.addWidget(visor, 3)
        layout.addLayout(cartoes)
        layout.addWidget(enviado, 1)

    def _botao(self, texto: str, acao, principal: bool = False) -> QPushButton:
        """Um botão que só vale conectado."""
        botao = QPushButton(texto, objectName="principal" if principal else "")
        botao.clicked.connect(lambda _=False: acao())
        self.acoes.append(botao)
        return botao

    def _teclas(self, combinacao: str) -> list[str]:
        """As teclas do botão `combinacao` para o sistema do agente selecionado."""
        sistema = self._sistemas.get(self.agente.nome) if self.agente else None
        return teclas_do_botao(combinacao, sistema).split()

    def _rotular_atalhos(self) -> None:
        """Mostra nos botões as teclas que serão enviadas ao agente selecionado."""
        for combinacao, botao in self.botoes_combo.items():
            botao.setText("+".join(self._teclas(combinacao)))

    def _sistema_recebido(self, nome: str, info: dict[str, Any]) -> None:
        """Guarda o sistema do agente (do SYSINFO) e atualiza os botões de atalho."""
        self._sistemas[nome] = str(info.get("sistema", ""))
        self._rotular_atalhos()

    def ao_mudar_agente(self) -> None:
        """Perdeu a conexão ou trocou de agente: para o modo ao vivo e limpa a imagem."""
        if not self.conectado:
            self.caixa_ao_vivo.setChecked(False)
        elif self.agente.nome not in self._sistemas and self.agente.nome not in self._sistema_pedido:
            self._sistema_pedido.add(self.agente.nome)
            self.pedir(Acao.SYSINFO, None, self._sistema_recebido, lambda nome, _erro: self._sistema_pedido.discard(nome))
        self._rotular_atalhos()
        self._pixmap = None
        self.imagem.setPixmap(QPixmap())
        self.imagem.setText(TEXTO_SEM_IMAGEM)
        self.rotulo_tela.clear()

    def atualizar_tela(self) -> None:
        """Pede uma captura nova da tela do agente. Ignora o pedido se outro está em curso."""
        if not self.conectado or self._pedindo:
            return
        self._pedindo = True
        self.pedir(
            Acao.SCREENSHOT,
            {"largura_max": LARGURA_PEDIDA, "qualidade": QUALIDADE_PEDIDA},
            self._tela_recebida,
            self._tela_falhou,
            timeout=10.0,
        )

    def _quadro_ao_vivo(self) -> None:
        """Um passo do modo ao vivo: pede o próximo quadro se o anterior já chegou."""
        self.atualizar_tela()

    def _alternar_ao_vivo(self, ligado: bool) -> None:
        """Liga ou desliga os pedidos periódicos. Ao ligar, já pede o primeiro quadro."""
        if ligado:
            self._relogio.start()
            self.atualizar_tela()
        else:
            self._relogio.stop()

    def _tela_recebida(self, nome: str, resultado: dict[str, Any]) -> None:
        """Mostra a imagem recebida, a menos que o operador já tenha trocado de agente."""
        self._pedindo = False
        if self.agente is None or nome != self.agente.nome:
            return
        pixmap = QPixmap()
        try:
            dados = decodificar_captura(resultado)
        except Exception as exc:
            self._tela_falhou(nome, str(exc))
            return
        if not pixmap.loadFromData(dados, "JPEG"):
            self._tela_falhou(nome, "a imagem recebida não pôde ser lida")
            return
        self._pixmap = pixmap
        self._ajustar_imagem()
        self.rotulo_tela.setText(
            f"{resultado['largura_original']}x{resultado['altura_original']} "
            f"(mostrando {resultado['largura']}x{resultado['altura']})"
        )

    def _tela_falhou(self, nome: str, erro: str) -> None:
        """Mostra o motivo da falha e desliga o modo ao vivo, para não repetir o erro."""
        self._pedindo = False
        self.caixa_ao_vivo.setChecked(False)
        if not self.conectado:  # a queda já limpou a imagem e tem aviso próprio
            return
        self._pixmap = None
        self.imagem.setPixmap(QPixmap())
        self.imagem.setText(SEM_CAPTURA_NO_AGENTE if "desconhecida" in erro else f"{nome}: {erro}")

    def _ajustar_imagem(self) -> None:
        """Redimensiona a imagem para caber na área, mantendo a proporção."""
        if self._pixmap is None:
            return
        self.imagem.setPixmap(
            self._pixmap.scaled(
                self.imagem.size(), Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
            )
        )

    def resizeEvent(self, evento) -> None:
        """Reajusta a imagem quando a janela muda de tamanho."""
        super().resizeEvent(evento)
        self._ajustar_imagem()

    def mover(self, absoluto: bool) -> None:
        """Move o cursor do agente para (x, y) ou desloca por (x, y)."""
        self.enviar(Acao.MOUSE_MOVE, {"x": self.campo_x.value(), "y": self.campo_y.value(), "abs": absoluto})

    def clicar(self) -> None:
        """Clica na posição atual do cursor do agente."""
        self.enviar(Acao.MOUSE_CLICK, {
            "botao": self.escolha_botao.currentData(), "duplo": self.caixa_duplo.isChecked(),
        })

    def rolar(self, dy: int) -> None:
        """Rola a roda do mouse (dy positivo sobe)."""
        self.enviar(Acao.MOUSE_SCROLL, {"dy": dy, "dx": 0})

    def digitar(self) -> None:
        """Digita no agente o texto do campo e o limpa."""
        texto = self.campo_texto.text()
        if texto and self.conectado:
            self.campo_texto.clear()
            self.enviar(Acao.KEY, {"texto": texto})

    def combinar(self, teclas: list[str]) -> None:
        """Pressiona as teclas juntas no agente."""
        self.enviar(Acao.KEY, {"combo": teclas})

    def combinar_digitada(self) -> None:
        """Envia a combinação escrita no campo, separada por espaços ou `+`."""
        teclas = self.campo_combo.text().replace("+", " ").split()
        if teclas:
            self.combinar(teclas)

    def enviar(self, acao: str, args: dict[str, Any]) -> None:
        """Envia uma entrada ao agente, na ordem dos cliques, e registra o desfecho."""
        if not self.conectado:
            return
        agente = self.agente
        descricao = f"{agente.nome}: {descrever_entrada(acao, args)}"

        def pedir() -> None:  # roda na thread única da fila
            try:
                resultado = _resultado(agente.conn.request(acao, args))
            except Exception as exc:
                self.janela.ponte.na_interface(self.registro.appendPlainText, f"{descricao} — erro: {exc}")
                return
            self.janela.ponte.na_interface(self._enviada, acao, descricao, resultado)

        self._fila.start(pedir)

    def _enviada(self, acao: str, descricao: str, resultado: dict[str, Any]) -> None:
        """Anota a entrada aceita pelo agente e a posição do cursor, quando ele a informa."""
        self.registro.appendPlainText(f"{descricao} — ok")
        if acao == Acao.MOUSE_MOVE:
            self.rotulo_cursor.setText(f"cursor: ({resultado['x']}, {resultado['y']})")
