@echo off
rem =====================================================================
rem  Inicia a INTERFACE do controlador (console do operador). Duplo clique.
rem  O endereco e o segredo sao informados na propria janela.
rem =====================================================================
setlocal
cd /d "%~dp0"

rem --- Ajustes opcionais. Vazio = usa o config.json ou os padroes. ---
set "AGENTE="
set "PORTA="

if not exist ".venv\Scripts\python.exe" (
    echo [!] Ambiente nao encontrado em .venv
    where uv >nul 2>nul
    if errorlevel 1 (
        echo     Instale o uv ^(https://docs.astral.sh/uv^) e rode: uv sync
        goto :fim
    )
    echo     Criando o ambiente com: uv sync
    uv sync || goto :fim
)

rem --- Segredo compartilhado: 1a linha do arquivo segredo.local (fora do Git).
rem --- Com o arquivo, o campo do segredo ja vem preenchido na janela.
if exist "segredo.local" set /p RAT_SECRET=<"segredo.local"

set "PYTHONPATH=%~dp0src"
set "ARGS="
if defined AGENTE set "ARGS=%ARGS% --host %AGENTE%"
if defined PORTA set "ARGS=%ARGS% --port %PORTA%"

".venv\Scripts\python.exe" -m controller.ui.app %ARGS%

:fim
echo.
echo Controlador encerrado.
pause
endlocal
