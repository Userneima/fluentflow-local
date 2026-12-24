# Create a Desktop shortcut command that keeps the current checkout path.
$ErrorActionPreference = "Stop"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$Repo = Split-Path -Parent (Split-Path -Parent $ScriptDir)
$Launcher = Join-Path $ScriptDir "FluentFlowLocal.cmd"
$Desktop = [Environment]::GetFolderPath("Desktop")
$Destination = Join-Path $Desktop "HourNote.cmd"

if (-not (Test-Path $Launcher)) {
    throw "找不到 ${Launcher}"
}

# chcp 65001: the file is UTF-8, and a Chinese user name or folder in the path
# reads wrong in the console's code page (GBK) otherwise.
$Content = "@echo off`r`nchcp 65001 >nul`r`nset `"FLUENTFLOW_REPO=$Repo`"`r`ncall `"$Launcher`"`r`n"
[System.IO.File]::WriteAllText($Destination, $Content, [System.Text.UTF8Encoding]::new($false))
Write-Host "已安装：${Destination}"

# The service runs in the background, so stopping it gets its own icon.
$StopScript = Join-Path $ScriptDir "stop-local.ps1"
$StopDestination = Join-Path $Desktop "停止 HourNote.cmd"
$StopContent = "@echo off`r`nchcp 65001 >nul`r`nset `"FLUENTFLOW_REPO=$Repo`"`r`npowershell.exe -NoProfile -ExecutionPolicy Bypass -File `"$StopScript`"`r`npause`r`n"
[System.IO.File]::WriteAllText($StopDestination, $StopContent, [System.Text.UTF8Encoding]::new($false))
Write-Host "已安装：${StopDestination}"
# Renamed from FluentFlow (2026-12-24): remove the shortcuts this script made
# under the old names; one is ours when it sets FLUENTFLOW_REPO.
foreach ($Old in @("FluentFlow Local.cmd", "停止 FluentFlow Local.cmd")) {
    $OldPath = Join-Path $Desktop $Old
    if ((Test-Path -LiteralPath $OldPath) -and ((Get-Content -Raw -LiteralPath $OldPath) -match "FLUENTFLOW_REPO=")) {
        Remove-Item -Force -LiteralPath $OldPath
        Write-Host "已删掉改名前的：${OldPath}"
    }
}
Start-Process explorer.exe -ArgumentList "/select,`"$Destination`""
