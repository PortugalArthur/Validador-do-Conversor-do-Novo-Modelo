# Inicializador portatil. Somente arquivos do perfil local sao preparados.
# ASCII intencional para compatibilidade com o Windows PowerShell 5.1.
[CmdletBinding()]
param(
    [switch]$SomentePreparar,
    [switch]$SemNavegador
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$projectRoot = [IO.Path]::GetFullPath($PSScriptRoot)
$localRoot = Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'ValidadorNewaveNovoModelo'
$logPath = $null
$transcriptStarted = $false
$setupLock = $null
$lockHeld = $false
$resultCode = 0

function Get-TextHash([string]$Text) {
    $sha = [Security.Cryptography.SHA256]::Create()
    try {
        return ([BitConverter]::ToString($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($Text)))).Replace('-', '').ToLowerInvariant()
    } finally { $sha.Dispose() }
}

function Invoke-Checked([string]$Executable, [string[]]$CommandArguments) {
    & $Executable @CommandArguments
    if ($LASTEXITCODE -ne 0) {
        throw "A preparacao falhou (codigo $LASTEXITCODE). Verifique a conexao com a internet e o registro indicado."
    }
}

function Test-Environment([string]$Python, [switch]$Dependencies) {
    if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) { return $false }
    $code = 'import sys; assert sys.version_info[:2] == (3, 14)'
    if ($Dependencies) { $code += '; import streamlit, pandas, numpy, pyarrow, inewave, openpyxl' }
    try {
        # Evita que mensagens de um ambiente incompleto interrompam a recuperacao.
        $oldPreference = $ErrorActionPreference
        $ErrorActionPreference = 'Continue'
        & $Python -I -c $code 2>&1 | Out-Null
        return ($LASTEXITCODE -eq 0)
    } catch { return $false }
    finally { $ErrorActionPreference = $oldPreference }
}

function Get-AvailablePort {
    for ($port = 8501; $port -le 8599; $port++) {
        $listener = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback, $port)
        try {
            $listener.Start()
            return $port
        } catch [Net.Sockets.SocketException] {
            continue
        } finally { $listener.Stop() }
    }
    throw 'As portas de 8501 a 8599 estao ocupadas. Feche uma execucao anterior e tente novamente.'
}

try {
    foreach ($relative in @('main.py', 'requirements.txt', 'app_unificada\aplicacao.py', 'modulos')) {
        if (-not (Test-Path -LiteralPath (Join-Path $projectRoot $relative))) {
            throw "A pasta esta incompleta: falta $relative. Baixe e extraia a pasta inteira."
        }
    }
    if (-not [Environment]::Is64BitOperatingSystem) {
        throw 'As bibliotecas deste validador exigem Windows de 64 bits.'
    }

    New-Item -ItemType Directory -Path $localRoot -Force | Out-Null
    $logDir = Join-Path $localRoot 'logs'
    New-Item -ItemType Directory -Path $logDir -Force | Out-Null
    $logPath = Join-Path $logDir ((Get-Date -Format 'yyyyMMdd-HHmmss') + "-$PID.log")
    Start-Transcript -LiteralPath $logPath | Out-Null
    $transcriptStarted = $true
    Write-Host "Pasta do programa: $projectRoot"
    Write-Host "Registro desta execucao: $logPath"

    # A chave inclui o caminho: uma copia ou mudanca de pasta ganha ambiente proprio.
    $caseKey = (Get-TextHash $projectRoot.ToLowerInvariant()).Substring(0, 20)
    $envDir = Join-Path $localRoot ("ambientes\" + $caseKey + '-py314')
    $python = Join-Path $envDir 'Scripts\python.exe'
    $marker = Join-Path $envDir 'dependencias.sha256'
    $requirements = Join-Path $projectRoot 'requirements.txt'
    $requirementsHash = (Get-FileHash -LiteralPath $requirements -Algorithm SHA256).Hash

    # Duas aberturas simultaneas nao podem instalar no mesmo ambiente.
    $setupLock = [Threading.Mutex]::new($false, 'Local\ValidadorNewaveNovoModelo-Preparacao')
    Write-Host 'Verificando o ambiente de execucao...'
    try { $lockHeld = $setupLock.WaitOne([TimeSpan]::FromMinutes(15)) }
    catch [Threading.AbandonedMutexException] { $lockHeld = $true }
    if (-not $lockHeld) { throw 'Outra janela ainda esta preparando o validador. Aguarde sua conclusao.' }

    $env:PYTHONUTF8 = '1'
    $env:PYTHONNOUSERSITE = '1'
    $env:PYTHONHOME = $null
    $env:PYTHONPATH = $null
    $env:VIRTUAL_ENV = $null
    $env:STREAMLIT_BROWSER_GATHER_USAGE_STATS = 'false'
    $env:UV_NO_CONFIG = '1'
    $env:UV_CACHE_DIR = Join-Path $localRoot 'cache'
    $env:UV_PYTHON_INSTALL_DIR = Join-Path $localRoot 'python'
    $env:UV_PYTHON_DOWNLOADS = 'automatic'
    $env:UV_LINK_MODE = 'copy'

    $healthy = Test-Environment $python
    $ready = $healthy -and (Test-Path -LiteralPath $marker)
    if ($ready) { $ready = ((Get-Content -LiteralPath $marker -Raw).Trim() -eq $requirementsHash) }
    if ($ready) { $ready = Test-Environment $python -Dependencies }

    if (-not $ready) {
        # Versao fixada e SHA-256 da distribuicao oficial. Nenhum instalador remoto e executado.
        $uvVersion = '0.11.16'
        $arch = if ($env:PROCESSOR_ARCHITECTURE -eq 'ARM64' -or $env:PROCESSOR_ARCHITEW6432 -eq 'ARM64') { 'aarch64' } else { 'x86_64' }
        $expectedHash = if ($arch -eq 'aarch64') { 'e4f8e70eb21f0f4efd2eeb159ab289f9a16057d59881a4475758be4ce39bc8c5' } else { 'dd9d6d6554bfab265bfa98aa8e8a406c5c3a7b97582f93de1f4d48d9154a0395' }
        $uvDir = Join-Path $localRoot ("ferramentas\uv-$uvVersion-$arch")
        $uv = Join-Path $uvDir 'uv.exe'
        if (-not (Test-Path -LiteralPath $uv -PathType Leaf)) {
            Write-Host 'Preparando o instalador de dependencias do validador...'
            New-Item -ItemType Directory -Path $uvDir -Force | Out-Null
            $archive = Join-Path $uvDir 'uv.zip'
            [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
            Invoke-WebRequest -UseBasicParsing -Uri "https://github.com/astral-sh/uv/releases/download/$uvVersion/uv-$arch-pc-windows-msvc.zip" -OutFile $archive -TimeoutSec 180
            if ((Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash.ToLowerInvariant() -ne $expectedHash) {
                throw 'O download do instalador nao passou na verificacao de integridade. Execute o BAT novamente.'
            }
            Expand-Archive -LiteralPath $archive -DestinationPath $uvDir -Force
        }

        # Trabalhar fora da pasta compartilhada impede o uso da .venv copiada.
        Set-Location -LiteralPath $localRoot
        if (-not $healthy) {
            if (Test-Path -LiteralPath $envDir) {
                # Preserva o ambiente anterior, sem excluir arquivos do usuario.
                $previousEnv = $envDir + '-anterior-' + [Guid]::NewGuid().ToString('N')
                $allowedRoot = [IO.Path]::GetFullPath((Join-Path $localRoot 'ambientes')) + '\'
                foreach ($movePath in @($envDir, $previousEnv)) {
                    if (-not [IO.Path]::GetFullPath($movePath).StartsWith($allowedRoot, [StringComparison]::OrdinalIgnoreCase)) {
                        throw 'O caminho do ambiente esta fora da pasta local do validador.'
                    }
                }
                Move-Item -LiteralPath $envDir -Destination $previousEnv
            }
            Write-Host 'Preparando Python 3.14. Se necessario, ele sera obtido automaticamente.'
            Invoke-Checked $uv @('venv', '--no-config', '--python', '3.14', $envDir)
        }
        Write-Host 'Instalando as bibliotecas. A primeira preparacao pode levar alguns minutos...'
        Invoke-Checked $uv @('pip', 'install', '--no-config', '--python', $python, '--requirements', $requirements)
        if (-not (Test-Environment $python -Dependencies)) { throw 'As dependencias nao passaram na verificacao. Consulte o registro desta execucao.' }
        [IO.File]::WriteAllText($marker, $requirementsHash, [Text.Encoding]::ASCII)
    }
    $setupLock.ReleaseMutex()
    $lockHeld = $false
    Write-Host "Ambiente preparado: $envDir"

    if (-not $SomentePreparar) {
        $port = Get-AvailablePort
        $headless = if ($SemNavegador) { 'true' } else { 'false' }
        Write-Host ''
        Write-Host "Abrindo o validador em http://localhost:$port"
        Write-Host 'Mantenha esta janela aberta enquanto utilizar o programa.'
        Write-Host 'Para encerrar, feche esta janela.'
        Set-Location -LiteralPath $projectRoot
        & $python -m streamlit run (Join-Path $projectRoot 'main.py') "--server.address=127.0.0.1" "--server.port=$port" "--server.headless=$headless" '--server.showEmailPrompt=false' '--browser.gatherUsageStats=false'
        $resultCode = $LASTEXITCODE
    }
} catch {
    Write-Host ''
    Write-Host ("ERRO: " + $_.Exception.Message) -ForegroundColor Red
    if ($logPath) { Write-Host "Registro de diagnostico: $logPath" }
    $resultCode = 1
} finally {
    if ($lockHeld) { $setupLock.ReleaseMutex() }
    if ($setupLock) { $setupLock.Dispose() }
    if ($transcriptStarted) { Stop-Transcript | Out-Null }
}
exit $resultCode
