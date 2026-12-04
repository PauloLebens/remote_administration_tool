#!/bin/bash
# =====================================================================
#  Inicia a INTERFACE do controlador (console do operador).
#  Duplo clique no Finder. Endereco e segredo sao informados na janela.
# =====================================================================
cd "$(dirname "$0")" || exit 1

# --- Ajustes opcionais. Vazio = usa o config.json ou os padroes. ---
AGENTE=""
PORTA=""

if [ ! -x ".venv/bin/python" ]; then
    echo "[!] Ambiente nao encontrado em .venv"
    if ! command -v uv >/dev/null 2>&1; then
        echo "    Instale o uv (https://docs.astral.sh/uv) e rode: uv sync"
        read -r -n 1 -s -p "Pressione uma tecla para fechar..."; echo
        exit 1
    fi
    echo "    Criando o ambiente com: uv sync"
    uv sync || { read -r -n 1 -s -p "Pressione uma tecla para fechar..."; echo; exit 1; }
fi

# --- Segredo compartilhado: 1a linha do arquivo segredo.local (fora do Git).
# --- Com o arquivo, o campo do segredo ja vem preenchido na janela.
if [ -f "segredo.local" ]; then
    read -r RAT_SECRET < "segredo.local"
    RAT_SECRET="${RAT_SECRET%$'\r'}"
    export RAT_SECRET
fi

export PYTHONPATH="$PWD/src"
ARGS=()
[ -n "$AGENTE" ] && ARGS+=(--host "$AGENTE")
[ -n "$PORTA" ] && ARGS+=(--port "$PORTA")

.venv/bin/python -m controller.ui.app "${ARGS[@]}"

echo
echo "Controlador encerrado."
read -r -n 1 -s -p "Pressione uma tecla para fechar..."; echo
