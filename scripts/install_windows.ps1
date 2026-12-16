# QUANT AI — instalador para Windows.
# Uso (PowerShell):  irm https://raw.githubusercontent.com/samuelotaku84-prog/quant-ai/main/scripts/install_windows.ps1 | iex
$ErrorActionPreference = "Stop"
$Repo = "samuelotaku84-prog/quant-ai"
$Dir  = Join-Path $env:USERPROFILE "quant-ai"

Write-Host "`n=== QUANT AI — instalação ===`n" -ForegroundColor Cyan

# 1) Python 3.11+
function Find-Python {
  foreach ($c in @("py -3.12", "py -3.11", "python")) {
    try { $v = & cmd /c "$c --version" 2>$null; if ($v -match "Python 3\.(1[1-9])") { return $c } } catch {}
  }
  return $null
}
$Py = Find-Python
if (-not $Py) {
  Write-Host "» Instalando Python 3.12 (winget)..."
  winget install -e --id Python.Python.3.12 --accept-source-agreements --accept-package-agreements | Out-Null
  $env:Path = [Environment]::GetEnvironmentVariable("Path","Machine") + ";" + [Environment]::GetEnvironmentVariable("Path","User")
  $Py = Find-Python
  if (-not $Py) { throw "Não consegui instalar o Python. Instale em https://www.python.org/downloads/ (marque 'Add to PATH') e rode de novo." }
}
Write-Host "» Python OK ($Py)"

# 2) Código (sem precisar de git: baixa o zip do GitHub)
Write-Host "» Baixando o QUANT AI em $Dir ..."
$Zip = Join-Path $env:TEMP "quant-ai.zip"
Invoke-WebRequest "https://codeload.github.com/$Repo/zip/refs/heads/main" -OutFile $Zip
$Tmp = Join-Path $env:TEMP "quant-ai-src"
if (Test-Path $Tmp) { Remove-Item $Tmp -Recurse -Force }
Expand-Archive $Zip $Tmp
New-Item -ItemType Directory -Force -Path $Dir | Out-Null
# atualiza o código preservando dados (var\) e configurações (.env)
Copy-Item -Path (Join-Path $Tmp "quant-ai-main\*") -Destination $Dir -Recurse -Force

# 3) Ambiente virtual + dependências
Set-Location $Dir
if (-not (Test-Path ".venv")) { & cmd /c "$Py -m venv .venv" }
& .\.venv\Scripts\python.exe -m pip install --upgrade pip -q
& .\.venv\Scripts\python.exe -m pip install -e . -q
Write-Host "» Dependências instaladas"

# 4) Atalho para iniciar
$Bat = Join-Path $Dir "INICIAR_QUANT_AI.bat"
"@echo off`r`ncd /d `"$Dir`"`r`n.venv\Scripts\quant-ai.exe start`r`npause" | Set-Content -Encoding ASCII $Bat
$Desk = [Environment]::GetFolderPath("Desktop")
Copy-Item $Bat (Join-Path $Desk "INICIAR QUANT AI.bat") -Force
Write-Host "» Atalho criado na Área de Trabalho: 'INICIAR QUANT AI'"

if ($env:QUANT_INSTALL_ONLY -eq "1") { Write-Host "» Instalação concluída"; return }

# 5) Telegram (opcional, mas é por onde chegam os sinais)
$r = Read-Host "`nQuer configurar o Telegram agora para receber os sinais no celular? (s/n)"
if ($r -match "^[sS]") { & .\.venv\Scripts\quant-ai.exe telegram }

# 6) Iniciar
Write-Host "`n» Iniciando o QUANT AI (deixe esta janela aberta; Ctrl+C para parar)...`n" -ForegroundColor Green
& .\.venv\Scripts\quant-ai.exe start
