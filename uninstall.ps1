#requires -Version 5.1
$AppName = "专注守卫"
$RunName = "FocusGuard"
$Target = Join-Path $env:LOCALAPPDATA "FocusGuard"
$RunKey = "HKCU:/Software/Microsoft/Windows/CurrentVersion/Run"

Get-Process -Name "FocusGuard" -ErrorAction SilentlyContinue | ForEach-Object {
    try { Stop-Process -Id $_.Id -Force -ErrorAction SilentlyContinue } catch {}
}
Start-Sleep -Milliseconds 600

if (Test-Path $RunKey) {
    Remove-ItemProperty -Path $RunKey -Name $RunName -ErrorAction SilentlyContinue
}
if (Test-Path $Target) {
    Remove-Item -LiteralPath $Target -Recurse -Force -ErrorAction SilentlyContinue
}
Write-Host "$AppName 已停止并移除，开机自启动项已取消。" -ForegroundColor Yellow
Write-Host "源码与安装包仍保留在原文件夹，可随时重新安装。"
