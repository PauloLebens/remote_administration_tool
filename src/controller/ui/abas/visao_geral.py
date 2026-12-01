"""Visão geral: SYSINFO (RF3), discos e o que a janela do agente está mostrando."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFormLayout, QGridLayout, QLabel, QProgressBar, QPushButton, QVBoxLayout,
)

from controller.controller import _tamanho
from controller.ui.abas.base import Aba, cartao
from controller.ui.dialogos import em_duas_linhas
from controller.ui.estilo import fonte_dados
from shared.protocol import Acao

AVISO_DO_AGENTE = "Esta máquina está sob controle remoto — Trabalho de SO"


def formatar_duracao(segundos: int) -> str:
    """Tempo ligado de forma legível: `2 d 3 h 4 min`."""
    minutos = segundos // 60
    dias, horas, minutos = minutos // 1440, minutos // 60 % 24, minutos % 60
    partes = [f"{dias} d"] if dias else []
    if dias or horas:
        partes.append(f"{horas} h")
    return " ".join([*partes, f"{minutos} min"])


class VisaoGeral(Aba):
    """Informações do sistema do agente selecionado."""

    titulo = "Visão geral"

    CAMPOS = ("Máquina", "Usuário", "Sistema", "Arquitetura", "Ligada há")

    def __init__(self, janela) -> None:
        """Monta os cartões de sistema, discos e janela do agente."""
        super().__init__(janela)
        self._infos: dict[str, dict[str, Any]] = {}  # última resposta de cada agente
        self._conexoes: dict[str, int] = {}

        sistema, dentro = cartao("Informações do sistema")
        formulario = QFormLayout()
        self.valores = {campo: QLabel("—") for campo in self.CAMPOS}
        for campo, rotulo in self.valores.items():
            rotulo.setFont(fonte_dados(10))
            rotulo.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            formulario.addRow(campo, rotulo)
        dentro.addLayout(formulario)
        self.rotulo_cpu, self.barra_cpu = QLabel("CPU"), QProgressBar(textVisible=False)
        self.rotulo_memoria, self.barra_memoria = QLabel("Memória"), QProgressBar(textVisible=False)
        for widget in (self.rotulo_cpu, self.barra_cpu, self.rotulo_memoria, self.barra_memoria):
            dentro.addWidget(widget)
        self.botao_atualizar = QPushButton("Atualizar")
        self.botao_atualizar.clicked.connect(self.atualizar)
        dentro.addWidget(self.botao_atualizar)
        dentro.addStretch()
        self.acoes.append(self.botao_atualizar)

        discos, dentro_discos = cartao("Discos")
        self.layout_discos = QVBoxLayout()
        dentro_discos.addLayout(self.layout_discos)
        dentro_discos.addStretch()

        janela_agente, dentro_janela = cartao("O que a máquina do agente está mostrando")
        self.rotulo_aviso = QLabel(AVISO_DO_AGENTE, objectName="agente_aviso", wordWrap=True)
        self.rotulo_controlador = QLabel()
        self.rotulo_fingerprint = QLabel()
        self.rotulo_fingerprint.setFont(fonte_dados(9))
        self.rotulo_fingerprint.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        for widget in (self.rotulo_aviso, self.rotulo_controlador, self.rotulo_fingerprint):
            dentro_janela.addWidget(widget)

        grade = QGridLayout(self)
        grade.addWidget(sistema, 0, 0)
        grade.addWidget(discos, 0, 1)
        grade.addWidget(janela_agente, 1, 0, 1, 2)
        grade.setColumnStretch(0, 1)
        grade.setColumnStretch(1, 1)
        grade.setRowStretch(2, 1)

    def ao_mudar_agente(self) -> None:
        """Mostra o que já se sabe do agente e pede o SYSINFO de uma conexão nova."""
        agente = self.agente
        self._mostrar(self._infos.get(agente.nome) if agente else None)
        self.rotulo_aviso.setVisible(self.conectado)
        if not self.conectado:
            self.rotulo_controlador.setText("Sem controle: nenhuma conexão ativa.")
            self.rotulo_fingerprint.clear()
            return
        local = agente.conn.endereco_local
        self.rotulo_controlador.setText(f"Controlador conectado: {local or '?'}")
        self.rotulo_fingerprint.setText(
            "Impressão digital do agente:\n" + em_duas_linhas(agente.conn.fingerprint or "?")
        )
        if self._conexoes.get(agente.nome) != id(agente.conn):
            self._conexoes[agente.nome] = id(agente.conn)
            self.atualizar()

    def atualizar(self) -> None:
        """Pede um SYSINFO novo."""
        self.pedir(Acao.SYSINFO, None, self._recebido)

    def _recebido(self, nome: str, info: dict[str, Any]) -> None:
        """Guarda a resposta e mostra se o agente dela ainda está selecionado."""
        self._infos[nome] = info
        if self.agente is not None and self.agente.nome == nome:
            self._mostrar(info)

    def _mostrar(self, info: dict[str, Any] | None) -> None:
        """Preenche os cartões; com None, limpa."""
        while self.layout_discos.count():
            self.layout_discos.takeAt(0).widget().deleteLater()
        if info is None:
            for rotulo in self.valores.values():
                rotulo.setText("—")
            self.rotulo_cpu.setText("CPU")
            self.rotulo_memoria.setText("Memória")
            self.barra_cpu.setValue(0)
            self.barra_memoria.setValue(0)
            return
        so, cpu, memoria = info["so"], info["cpu"], info["memoria"]
        for campo, texto in zip(self.CAMPOS, (
            info["hostname"], info["usuario"], f"{so['sistema']} {so['release']}",
            so["arquitetura"], formatar_duracao(info["uptime_s"]),
        )):
            self.valores[campo].setText(str(texto))
        self.rotulo_cpu.setText(f"CPU: {cpu['uso_percentual']}% de {cpu['nucleos_logicos']} núcleos")
        self.barra_cpu.setValue(round(cpu["uso_percentual"]))
        self.rotulo_memoria.setText(
            f"Memória: {_tamanho(memoria['usada'])} de {_tamanho(memoria['total'])} ({memoria['percentual']}%)"
        )
        self.barra_memoria.setValue(round(memoria["percentual"]))
        for disco in info["discos"]:
            self.layout_discos.addWidget(QLabel(
                f"{disco['ponto']}   {_tamanho(disco['usado'])} de {_tamanho(disco['total'])}"
                f"  ({disco['percentual']}%)"
            ))
            barra = QProgressBar(textVisible=False)
            barra.setValue(round(disco["percentual"]))
            self.layout_discos.addWidget(barra)
