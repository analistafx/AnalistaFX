@echo off
REM Mesa Institucional IA (SIMULACAO) - abre o painel em http://127.0.0.1:8000
cd /d "%~dp0"
start "" http://127.0.0.1:8000
.venv\Scripts\python app.py
