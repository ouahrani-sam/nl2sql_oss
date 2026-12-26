# Called by install.sh on Windows with an AMD card: runs the language model in Ollama for Windows, on the card.
# Each step is skipped when it is already done.
$ErrorActionPreference = "Stop"
$exe = Join-Path $env:LOCALAPPDATA "Programs\Ollama\ollama.exe"
$app = Join-Path $env:LOCALAPPDATA "Programs\Ollama\ollama app.exe"
$rule = "Ollama for WSL only"

if (-not (Test-Path $exe)) {
    if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
        Write-Output "Install Ollama from https://ollama.com/download/windows, then run install.sh again"; exit 1
    }
    Write-Output "Installing Ollama for Windows..."
    winget install --id Ollama.Ollama --exact --silent --accept-source-agreements --accept-package-agreements | Out-Null
    if (-not (Test-Path $exe)) { Write-Output "Ollama could not be installed"; exit 1 }
}

$changed = $false
foreach ($setting in @(@("OLLAMA_HOST", "0.0.0.0:11434"), @("OLLAMA_VULKAN", "1"))) {
    if ([Environment]::GetEnvironmentVariable($setting[0], "User") -ne $setting[1]) {
        [Environment]::SetEnvironmentVariable($setting[0], $setting[1], "User")
        $changed = $true
    }
    Set-Item -Path "Env:$($setting[0])" -Value $setting[1]
}

# The rule comes first: without it, opening the port would make Windows ask about every network
if (-not (Get-NetFirewallRule -DisplayName $rule -ErrorAction SilentlyContinue)) {
    Write-Output "Windows asks for permission to add the firewall rule"
    $command = "New-NetFirewallRule -DisplayName '$rule' -Direction Inbound -Protocol TCP -LocalPort 11434 " +
               "-Program '$exe' -RemoteAddress 172.16.0.0/12 -Action Allow"
    try { Start-Process powershell -Verb RunAs -Wait -WindowStyle Hidden -ArgumentList "-NoProfile", "-Command", $command }
    catch { Write-Output "Permission was refused"; exit 1 }
    if (-not (Get-NetFirewallRule -DisplayName $rule -ErrorAction SilentlyContinue)) { Write-Output "The rule was not added"; exit 1 }
}

$running = Get-Process -Name "ollama", "ollama app" -ErrorAction SilentlyContinue
if ($changed -or -not $running) {
    if ($running) { $running | Stop-Process -Force; Start-Sleep -Seconds 2 }
    # Started by Windows itself, so that it keeps running after this script
    Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{ CommandLine = "`"$app`"" } | Out-Null
    Write-Output "Ollama for Windows started"
} else {
    Write-Output "Ollama for Windows is already set up"
}
