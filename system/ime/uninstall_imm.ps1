# 极简拼音（IMM32 版）：卸载键盘布局（需要管理员）
$ErrorActionPreference = 'Stop'
$IsAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $IsAdmin) {
    Start-Process powershell -Verb RunAs -ArgumentList @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$PSCommandPath`"")
    exit 0
}

try {
    $text = '极简拼音'
    $ids = @()
    Get-ChildItem 'HKLM:\SYSTEM\CurrentControlSet\Control\Keyboard Layouts' | ForEach-Object {
        $p = Get-ItemProperty $_.PSPath -ErrorAction SilentlyContinue
        if ($p.'IME File' -eq 'JiJianPinyin.ime') { $ids += $_.PSChildName }
    }
    foreach ($id in $ids) {
        Write-Host "移除布局 $id"
        Remove-Item -Path "HKLM:\SYSTEM\CurrentControlSet\Control\Keyboard Layouts\$id" -Recurse -Force -ErrorAction SilentlyContinue
        Remove-Item -Path "HKLM:\SYSTEM\CurrentControlSet\Control\Keyboard Layouts\Wow6432Node\$id" -Recurse -Force -ErrorAction SilentlyContinue
        $props = (Get-ItemProperty -Path 'HKCU:\Keyboard Layout\Preload' -ErrorAction SilentlyContinue).PSObject.Properties
        foreach ($p in $props) {
            if ($p.Name -match '^[0-9]+$' -and ([string]$p.Value).ToUpper() -eq $id.ToUpper()) {
                Remove-ItemProperty -Path 'HKCU:\Keyboard Layout\Preload' -Name $p.Name -ErrorAction SilentlyContinue
            }
        }
    }
    Remove-Item -LiteralPath (Join-Path $env:WINDIR 'System32\JiJianPinyin.ime') -Force -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath (Join-Path $env:WINDIR 'SysWOW64\JiJianPinyin.ime') -Force -ErrorAction SilentlyContinue
    Get-Process ctfmon -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
    Start-Sleep -Milliseconds 400
    Start-Process "$env:WINDIR\System32\ctfmon.exe" | Out-Null
    Write-Host "已卸载（文本=$text，共 $($ids.Count) 项）"
} catch {
    Write-Host "卸载失败：$($_.Exception.Message)"
    Start-Sleep -Seconds 5
    exit 1
}
