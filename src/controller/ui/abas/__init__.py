"""Abas da janela do controlador, na ordem em que aparecem. Uma aba nova entra aqui."""

from controller.ui.abas.arquivos import Arquivos
from controller.ui.abas.processos import Processos
from controller.ui.abas.tela import TelaRemota
from controller.ui.abas.terminal import Terminal
from controller.ui.abas.visao_geral import VisaoGeral

ABAS = (VisaoGeral, Terminal, Arquivos, TelaRemota, Processos)
