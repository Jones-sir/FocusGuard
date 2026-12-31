#requires -Version 5.1
$ErrorActionPreference = "Stop"
$AppName = "专注守卫"
$RunName = "FocusGuard"
$Source = Join-Path $PSScriptRoot "dist\FocusGuard"
if (-not (Test-Path (Join-Path $Source "FocusGuard.exe"))) {
    # 发布包解压后的目录结构：FocusGuard.exe 与本脚本位于同一层
    if (Test-Path (Join-Path $PSScriptRoot "FocusGuard.exe")) {
        $Source = $PSScriptRoot
    }
}
$Target = Join-Path $env:LOCALAPPDATA "FocusGuard"
$Exe = Join-Path $Target "FocusGuard.exe"
$RunKey = "HKCU:/Software/Microsoft/Windows/CurrentVersion/Run"

if (-not (Test-Path (Join-Path $Source "FocusGuard.exe"))) {
    Write-Host "未找到程序文件：$Source\FocusGuard.exe" -ForegroundColor Red
    Write-Host "请确认本脚本与 FocusGuard.exe 位于同一目录（源码目录下则应在 dist\FocusGuard 中）。"
    exit 1
}
$SameDir = ([System.IO.Path]::GetFullPath($Source).TrimEnd('\') -ieq [System.IO.Path]::GetFullPath($Target).TrimEnd('\'))

Get-Process -Name "FocusGuard" -ErrorAction SilentlyContinue | ForEach-Object {
    try { Stop-Process -Id $_.Id -Force -ErrorAction SilentlyContinue } catch {}
}
Start-Sleep -Milliseconds 500

if (-not $SameDir) {
    if (-not (Test-Path $Target)) { New-Item -ItemType Directory -Path $Target -Force | Out-Null }
    Copy-Item -Path (Join-Path $Source "*") -Destination $Target -Recurse -Force
}

New-Item -Path $RunKey -Force | Out-Null
Set-ItemProperty -Path $RunKey -Name $RunName -Value ('"' + $Exe + '"')

Start-Process -FilePath $Exe -WorkingDirectory $Target
Start-Sleep -Milliseconds 1200

Write-Host ""
Write-Host "  $AppName 安装完成" -ForegroundColor Green
Write-Host "  程序位置：$Exe"
Write-Host "  开机自启：已写入 HKCU\Software\Microsoft\Windows\CurrentVersion\Run\$RunName"
Write-Host "  运行状态：已在后台启动（没有任务栏按钮，托盘图标位于右下角 ^ 隐藏图标中）"
Write-Host ""
Write-Host "  如需卸载，请运行 uninstall.cmd。"
