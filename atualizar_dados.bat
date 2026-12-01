@echo off
chcp 65001 >nul
rem Reimporta NE, NC, saldos de credito, pregoes e sincroniza o banco de consulta no Drive.
cd /d "%~dp0"
py -3 -X utf8 -m app.importadores todos
pause
