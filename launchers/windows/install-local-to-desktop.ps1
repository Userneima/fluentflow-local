# Create a Desktop shortcut command that keeps the current checkout path.
$ErrorActionPreference = "Stop"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$Repo = Split-Path -Parent (Split-Path -Parent $ScriptDir)
$Launcher = Join-Path $ScriptDir "FluentFlowLocal.cmd"
$Desktop = [Environment]::GetFolderPath("Desktop")
$Name = "HourNote"

if (-not (Test-Path $Launcher)) {
    throw "找不到 ${Launcher}"
}

# A shortcut is ours when it sets FLUENTFLOW_REPO. A HourNote.cmd that is not
# ours stays untouched and the icons keep the name from before the rename.
function Test-Foreign([string]$Path) {
    (Test-Path -LiteralPath $Path) -and -not ((Get-Content -Raw -LiteralPath $Path) -match "FLUENTFLOW_REPO=")
}
function Test-NameTaken([string]$N) {
    (Test-Foreign (Join-Path $Desktop "$N.cmd")) -or (Test-Foreign (Join-Path $Desktop "停止 $N.cmd"))
}
if (Test-NameTaken "HourNote") {
    if (Test-NameTaken "FluentFlow Local") {
        throw "桌面上的 HourNote.cmd 和 FluentFlow Local.cmd（或对应的停止图标）不是 HourNote 装的，没有覆盖；挪走其中一组再装"
    }
    Write-Host "桌面上已有不是 HourNote 装的同名图标，不动它，图标照旧叫「FluentFlow Local」。"
    $Name = "FluentFlow Local"
}
$Destination = Join-Path $Desktop "$Name.cmd"

# chcp 65001: the file is UTF-8, and a Chinese user name or folder in the path
# reads wrong in the console's code page (GBK) otherwise.
$Content = "@echo off`r`nchcp 65001 >nul`r`nset `"FLUENTFLOW_REPO=$Repo`"`r`ncall `"$Launcher`"`r`n"
[System.IO.File]::WriteAllText($Destination, $Content, [System.Text.UTF8Encoding]::new($false))
Write-Host "已安装：${Destination}"

# The service runs in the background, so stopping it gets its own icon.
$StopScript = Join-Path $ScriptDir "stop-local.ps1"
$StopDestination = Join-Path $Desktop "停止 $Name.cmd"
$StopContent = "@echo off`r`nchcp 65001 >nul`r`nset `"FLUENTFLOW_REPO=$Repo`"`r`npowershell.exe -NoProfile -ExecutionPolicy Bypass -File `"$StopScript`"`r`npause`r`n"
[System.IO.File]::WriteAllText($StopDestination, $StopContent, [System.Text.UTF8Encoding]::new($false))
Write-Host "已安装：${StopDestination}"
# Renamed from FluentFlow (2026-12-24): remove the shortcuts this script made
# under the old names; one is ours when it sets FLUENTFLOW_REPO.
foreach ($Old in @("FluentFlow Local.cmd", "停止 FluentFlow Local.cmd")) {
    $OldPath = Join-Path $Desktop $Old
    if ($Name -ne "FluentFlow Local" -and (Test-Path -LiteralPath $OldPath) -and -not (Test-Foreign $OldPath)) {
        Remove-Item -Force -LiteralPath $OldPath
        Write-Host "已删掉改名前的：${OldPath}"
    }
}
Start-Process explorer.exe -ArgumentList "/select,`"$Destination`""
