@echo off
setlocal DisableDelayedExpansion
rem Evita herdar modulos incompativeis de terminais PowerShell de outra versao.
set "PSModulePath="
title VALIDADOR NEWAVE - NOVO MODELO
echo.
echo Preparando o validador. Aguarde esta janela abrir o navegador.
echo Na primeira execucao, mantenha a conexao com a internet.
echo.
if not exist "%~dp0iniciar_validador.ps1" goto arquivo_ausente
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0iniciar_validador.ps1" %*
set "VALIDADOR_RESULTADO=%ERRORLEVEL%"
if "%VALIDADOR_RESULTADO%"=="0" exit /b 0
echo.
echo Nao foi possivel iniciar o validador. Consulte a mensagem acima.
echo O caminho do registro de diagnostico aparece nesta janela.
pause
exit /b %VALIDADOR_RESULTADO%

:arquivo_ausente
echo O arquivo iniciar_validador.ps1 nao foi encontrado ao lado deste BAT.
echo Baixe e extraia a pasta completa do validador antes de executar.
pause
exit /b 1
