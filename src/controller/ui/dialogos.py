"""Diálogos: conectar, confirmar a impressão digital e confirmar uma ação destrutiva."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QFormLayout, QLabel, QLineEdit, QMessageBox, QPushButton,
    QVBoxLayout, QWidget,
)

from controller.ui.estilo import fonte_dados
from shared.auth import check_secret
from shared.config import separar_endereco


def em_duas_linhas(fingerprint: str) -> str:
    """Quebra a impressão digital ao meio, para caber inteira e ser conferida até o fim."""
    partes = fingerprint.split(":")
    if len(partes) != 33:  # prefixo + 32 octetos
        return fingerprint
    return ":".join(partes[:17]) + ":\n" + ":".join(partes[17:])


class DialogoConectar(QDialog):
    """Pede endereço, porta, nome opcional e o segredo compartilhado.

    O segredo fica num campo de senha e só em memória: nunca vai para disco nem para o log.
    """

    def __init__(
        self, pai: QWidget | None, porta_padrao: int, endereco: str = "", segredo: str = ""
    ) -> None:
        """`endereco` e `segredo` preenchem os campos quando já se sabe o valor."""
        super().__init__(pai)
        self.setWindowTitle("Conectar a um agente")
        self.setMinimumWidth(420)
        self._porta_padrao = porta_padrao
        self.campo_endereco = QLineEdit(endereco, placeholderText="192.168.0.21 ou lab-pc:5055")
        self.campo_nome = QLineEdit(placeholderText="opcional: o padrão é o nome da máquina")
        self.campo_segredo = QLineEdit(segredo, echoMode=QLineEdit.EchoMode.Password)
        self.rotulo_erro = QLabel(objectName="erro", wordWrap=True)
        self.rotulo_erro.hide()

        formulario = QFormLayout()
        formulario.addRow("Endereço", self.campo_endereco)
        formulario.addRow("Nome", self.campo_nome)
        formulario.addRow("Segredo", self.campo_segredo)
        botoes = QDialogButtonBox()
        botoes.addButton("Cancelar", QDialogButtonBox.ButtonRole.RejectRole)
        conectar = QPushButton("Conectar", objectName="principal", default=True)
        botoes.addButton(conectar, QDialogButtonBox.ButtonRole.AcceptRole)
        botoes.accepted.connect(self.accept)
        botoes.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addLayout(formulario)
        layout.addWidget(self.rotulo_erro)
        layout.addWidget(botoes)

    def valores(self) -> tuple[str, int, str | None, str]:
        """(host, porta, nome ou None, segredo). Levanta ValueError se algo estiver errado."""
        host, porta = separar_endereco(self.campo_endereco.text().strip(), self._porta_padrao)
        nome = self.campo_nome.text().strip() or None
        if nome is not None and any(c.isspace() for c in nome):
            raise ValueError("o nome não pode ter espaços")
        return host, porta, nome, check_secret(self.campo_segredo.text())

    def accept(self) -> None:
        """Só fecha se os campos forem válidos; senão mostra o motivo."""
        try:
            self.valores()
        except ValueError as exc:
            self.rotulo_erro.setText(str(exc))
            self.rotulo_erro.show()
            return
        super().accept()


class DialogoConfianca(QDialog):
    """Primeira conexão com um agente: o operador compara a impressão digital com a da janela
    do agente antes de confiar. Recusar é a opção padrão.
    """

    def __init__(self, pai: QWidget | None, host: str, porta: int, fingerprint: str) -> None:
        """Monta o diálogo para o agente em `host:porta`."""
        super().__init__(pai)
        self.setWindowTitle("Confirmar impressão digital")
        titulo = QLabel(f"Primeira conexão com {host}:{porta}", objectName="titulo")
        self.rotulo_fingerprint = QLabel(em_duas_linhas(fingerprint))
        self.rotulo_fingerprint.setFont(fonte_dados(10))
        self.rotulo_fingerprint.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        instrucao = QLabel(
            "Compare com a janela do agente. Se for diferente, não confie.\n"
            "Confira com calma: se o prazo do agente vencer, o controlador conecta de novo.",
            wordWrap=True,
        )
        botoes = QDialogButtonBox()
        recusar = QPushButton("Recusar", default=True)
        confiar = QPushButton("Confiar", objectName="principal", autoDefault=False)
        botoes.addButton(recusar, QDialogButtonBox.ButtonRole.RejectRole)
        botoes.addButton(confiar, QDialogButtonBox.ButtonRole.AcceptRole)
        botoes.accepted.connect(self.accept)
        botoes.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        for widget in (titulo, self.rotulo_fingerprint, instrucao, botoes):
            layout.addWidget(widget)


def confirmar(pai: QWidget | None, titulo: str, pergunta: str) -> bool:
    """Pergunta antes de uma ação destrutiva. Cancelar é a opção padrão."""
    caixa = QMessageBox(QMessageBox.Icon.Warning, titulo, pergunta, parent=pai)
    sim = caixa.addButton(titulo, QMessageBox.ButtonRole.DestructiveRole)
    sim.setObjectName("perigo")
    caixa.setDefaultButton(caixa.addButton("Cancelar", QMessageBox.ButtonRole.RejectRole))
    caixa.exec()
    return caixa.clickedButton() is sim
