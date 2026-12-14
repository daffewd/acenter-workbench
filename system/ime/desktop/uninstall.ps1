# 极简拼音 · 桌面版卸载（免管理员）
$ErrorActionPreference = 'Stop'

Get-Process JiJianPinyin -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
Start-Sleep -Milliseconds 300

$runKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run'
if (Get-ItemProperty -Path $runKey -Name 'JiJianPinyin' -ErrorAction SilentlyContinue) {
    Remove-ItemProperty -Path $runKey -Name 'JiJianPinyin' -Force
    Write-Host '已移除开机启动项'
}

foreach ($lnk in @(
    (Join-Path ([Environment]::GetFolderPath('Desktop')) '极简拼音.lnk'),
    (Join-Path ([Environment]::GetFolderPath('Programs')) '极简拼音.lnk')
)) {
    if (Test-Path -LiteralPath $lnk) {
        Remove-Item -LiteralPath $lnk -Force
        Write-Host "已删除 $lnk"
    }
}

$Dest = Join-Path $env:LOCALAPPDATA 'JiJianPinyin'
if (Test-Path -LiteralPath $Dest) {
    Remove-Item -LiteralPath $Dest -Recurse -Force
    Write-Host "已删除 $Dest"
}

Write-Host '卸载完成。'
