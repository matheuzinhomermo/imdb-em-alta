# IMDb em alta — instala o coletor de notas no seu PC.
# Rode no PowerShell com:
#   irm https://raw.githubusercontent.com/matheuzinhomermo/imdb-em-alta-coletor/main/instalar.ps1 | iex

$ErrorActionPreference = "Stop"
$pasta = Join-Path $env:USERPROFILE "imdb-coletor"
$base = "https://raw.githubusercontent.com/matheuzinhomermo/imdb-em-alta-coletor/main"

Write-Host ""
Write-Host "== Instalando o coletor de notas do IMDb em alta ==" -ForegroundColor Cyan

# 1. Python (aceita o instalado pelo site python.org, com o "py", ou o da Microsoft Store)
$python = $null
foreach ($cmd in @("py", "python")) {
    if ($python) { break }
    if (-not (Get-Command $cmd -ErrorAction SilentlyContinue)) { continue }
    try {
        if ($cmd -eq "py") { $exe = (& py -3 -c "import sys; print(sys.executable)" 2>$null) }
        else { $exe = (& python -c "import sys; print(sys.executable)" 2>$null) }
        if ($exe -and (Test-Path ($exe | Select-Object -Last 1))) { $python = ($exe | Select-Object -Last 1).Trim() }
    } catch { }
}
if (-not $python) {
    Write-Host "Nao encontrei o Python. Instale pela Microsoft Store (procure 'Python 3.12') e rode este comando de novo." -ForegroundColor Red
    return
}
$pythonw = Join-Path (Split-Path $python) "pythonw.exe"
if (-not (Test-Path $pythonw)) { $pythonw = $python }
Write-Host "Python encontrado: $python"

# 2. Pasta e programa
New-Item -ItemType Directory -Force -Path $pasta | Out-Null
Invoke-WebRequest "$base/coletor.py?t=$(Get-Date -Format yyyyMMddHHmmss)" -OutFile (Join-Path $pasta "coletor.py") -UseBasicParsing
Write-Host "Programa salvo em $pasta"

# 3. Biblioteca que controla o Edge (usa o Edge que ja esta instalado; nao baixa outro navegador)
Write-Host "Instalando a biblioteca do navegador (pode levar 1 ou 2 minutos)..."
& $python -m pip install --user --quiet --disable-pip-version-check playwright
if ($LASTEXITCODE -ne 0) { Write-Host "A instalacao da biblioteca falhou. Me mande a mensagem acima." -ForegroundColor Red; return }

# 4. Chave do GitHub (fica so neste PC, na pasta do coletor)
$arqToken = Join-Path $pasta "token.txt"
if (-not (Test-Path $arqToken)) {
    $seguro = Read-Host "Cole a chave do GitHub (ela nao aparece na tela) e aperte Enter" -AsSecureString
    $token = [Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR($seguro))
    Set-Content -Path $arqToken -Value $token.Trim() -NoNewline -Encoding ascii
    Write-Host "Chave guardada."
} else {
    Write-Host "Chave ja estava guardada."
}

# 5. Agendamento: todo dia as 9h e sempre que voce entrar no Windows; se o PC estiver
#    desligado no horario, roda assim que ligar. Nunca roda duas vezes ao mesmo tempo.
$acao = New-ScheduledTaskAction -Execute $pythonw -Argument "`"$(Join-Path $pasta 'coletor.py')`"" -WorkingDirectory $pasta
$gatilhos = @(
    (New-ScheduledTaskTrigger -Daily -At 9:00),
    (New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME")
)
$config = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Hours 6) -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName "IMDb em alta - coleta de notas" -Action $acao -Trigger $gatilhos -Settings $config -Force | Out-Null
Write-Host "Agendamento criado: todo dia as 9h e ao entrar no Windows."

# 6. Primeira coleta agora
Write-Host "Fazendo a primeira coleta agora (leva uns minutos)..." -ForegroundColor Cyan
& $python (Join-Path $pasta "coletor.py")
if ($LASTEXITCODE -eq 0) {
    Write-Host "Pronto! A coleta funcionou. Daqui para frente ela roda sozinha." -ForegroundColor Green
} else {
    Write-Host "A coleta deu erro. Me mande as ultimas linhas de $pasta\coletor.log" -ForegroundColor Red
}
