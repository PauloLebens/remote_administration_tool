"""Ponto de entrada da interface gráfica: python -m controller.ui.app

Aceita os mesmos argumentos da CLI (--config, --host, --port, --fingerprint). O segredo é
pedido no diálogo de conexão, já preenchido se a variável RAT_SECRET existir.
"""

from __future__ import annotations

import sys

from PySide6.QtWidgets import QApplication

from controller.controller import _config_da_linha_de_comando
from controller.ui.estilo import aplicar
from controller.ui.janela import JanelaControlador
from shared.log import setup_logging


def main(argv: list[str] | None = None) -> None:
    """Lê a configuração, abre a janela e roda até ela ser fechada.

    Com `--host`, o diálogo de conexão já abre preenchido com o endereço.
    """
    argv = sys.argv[1:] if argv is None else argv
    config = _config_da_linha_de_comando(argv)
    log = setup_logging("controlador", config.arquivo_log)
    app = QApplication(sys.argv[:1])
    aplicar(app)
    janela = JanelaControlador(config, log=log)
    janela.show()
    if any(a == "--host" or a.startswith("--host=") for a in argv):
        janela.abrir_conexao(f"{config.host}:{config.porta}")
    app.exec()


if __name__ == "__main__":
    main()
