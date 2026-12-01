@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ============================================================================
echo  1/2. ATUALIZANDO INDICES DE REQUISICOES + BANCO DE CONSULTA NO DRIVE
echo ============================================================================
py -3 -X utf8 -m app.importadores todos
if errorlevel 1 (
    echo.
    echo [ERRO] Falha na importacao dos dados. Publicacao no Cloud Run cancelada.
    pause
    exit /b 1
)

echo.
echo ============================================================================
echo  2/2. PUBLICANDO REQUISICOES-BCMS NO GOOGLE CLOUD RUN (southamerica-east1)
echo ============================================================================
set "CLOUDSDK_METRICS_ENVIRONMENT=datacloud.antigravity"
call gcloud.cmd run deploy requisicoes-bcms --source . --region southamerica-east1 --project supple-tracker-510713-q7 --allow-unauthenticated --set-env-vars REQEMP_HOSTS=*
if errorlevel 1 (
    echo.
    echo [ERRO] Falha ao publicar no Google Cloud Run.
    pause
    exit /b 1
)

echo.
echo [OK] Site de requisicoes no Cloud Run e banco de consulta no Drive atualizados!
pause
