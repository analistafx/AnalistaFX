@echo off
REM Instala o FX Analista (so na primeira vez). Precisa do Python 3.11 ou mais novo.
cd /d "%~dp0"
echo Instalando o FX Analista...
where py >nul 2>nul && (py -3 -m venv .venv) || (python -m venv .venv)
if not exist .venv\Scripts\python.exe (
  echo.
  echo [ERRO] Python nao encontrado. Instale em https://www.python.org/downloads/ marcando "Add Python to PATH" e rode de novo.
  pause
  exit /b 1
)
.venv\Scripts\python -m pip install --upgrade pip
.venv\Scripts\python -m pip install -r requirements.txt
if not exist .env copy .env.example .env >nul
echo.
echo Pronto! Agora e so abrir o MetaTrader 5 logado e dar dois cliques em iniciar.bat
pause
