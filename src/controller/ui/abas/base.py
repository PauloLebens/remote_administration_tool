"""O que toda aba tem em comum: o agente selecionado e os pedidos em segundo plano."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Callable

from PySide6.QtWidgets import QFrame, QLabel, QVBoxLayout, QWidget

from controller.controller import _resultado
from controller.gerenciador import CONECTADO, Agente

if TYPE_CHECKING:
    from controller.ui.janela import JanelaControlador


def cartao(titulo: str) -> tuple[QFrame, QVBoxLayout]:
    """Um painel com título; devolve o painel e o layout onde pôr o conteúdo."""
    quadro = QFrame(objectName="cartao")
    layout = QVBoxLayout(quadro)
    layout.addWidget(QLabel(titulo, objectName="fraco"))
    return quadro, layout


class Aba(QWidget):
    """Base das abas. As subclasses definem `titulo`, preenchem `self.acoes` com os widgets
    que só fazem sentido conectados e sobrescrevem `ao_mudar_agente`.
    """

    titulo = ""

    def __init__(self, janela: JanelaControlador) -> None:
        """`janela` fornece o gerenciador, a ponte, a configuração, os avisos e a confirmação."""
        super().__init__()
        self.janela = janela
        self.agente: Agente | None = None
        self.acoes: list[QWidget] = []

    @property
    def conectado(self) -> bool:
        """True se há um agente selecionado e conectado."""
        return self.agente is not None and self.agente.estado == CONECTADO

    def definir_agente(self, agente: Agente | None) -> None:
        """Chamada quando o operador troca de agente ou o estado dele muda."""
        self.agente = agente
        for widget in self.acoes:
            widget.setEnabled(self.conectado)
        self.ao_mudar_agente()

    def ao_mudar_agente(self) -> None:
        """Ponto para a aba atualizar o que mostra. Por padrão, nada."""

    def pedir(
        self,
        acao: str,
        args: dict[str, Any] | None,
        ao_concluir: Callable[[str, Any], None],
        ao_falhar: Callable[[str, str], None] | None = None,
        timeout: float | None = None,
    ) -> None:
        """Pede `acao` ao agente atual, fora da thread da interface.

        As respostas chegam com o nome do agente que as pediu: quando vierem, o operador já
        pode estar olhando outro. Sem `ao_falhar`, o erro aparece no topo da janela.
        """
        if not self.conectado:
            return
        agente = self.agente

        def falhou(exc: Exception) -> None:
            if ao_falhar is not None:
                ao_falhar(agente.nome, str(exc))
            elif agente.conn.connected:  # a queda da conexão já tem aviso próprio
                self.janela.mostrar_erro(f"{agente.nome}: {exc}")

        self.janela.ponte.em_segundo_plano(
            lambda: _resultado(agente.conn.request(acao, args, timeout=timeout)),
            lambda resultado: ao_concluir(agente.nome, resultado),
            falhou,
        )
