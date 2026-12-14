# 极简拼音：卸载系统输入法（需管理员）
$ErrorActionPreference = 'Stop'
$Trace = Join-Path $env:TEMP 'jijian_ime_uninstall.log'
function Log([string]$m) { "$(Get-Date -Format 'HH:mm:ss') $m" | Out-File -FilePath $Trace -Append -Encoding utf8 }

$IsAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
Log "start admin=$IsAdmin"
if (-not $IsAdmin) {
    Start-Process powershell -Verb RunAs -ArgumentList @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$PSCommandPath`"")
    exit
}

$Dest = Join-Path $env:ProgramFiles 'JiJianPinyin'
$x64 = Join-Path $Dest 'PinyinTip.x64.dll'
$x86 = Join-Path $Dest 'PinyinTip.x86.dll'

Get-Process ctfmon -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
Start-Sleep -Milliseconds 500

if (Test-Path $x64) { & "$env:WINDIR\System32\regsvr32.exe" /s /u $x64 }
if (Test-Path $x86) { & "$env:WINDIR\SysWOW64\regsvr32.exe" /s /u $x86 }
Log 'regsvr32 unregister done'

# 清理残留注册项（regsvr32 未能清干净的兜底）
$clsid = '{9C2F9E2A-6C3B-4F57-9E3A-3C7D1B2A5E01}'
foreach ($k in @(
    "HKLM:\SOFTWARE\Microsoft\CTF\TIP\$clsid",
    "HKLM:\SOFTWARE\Classes\CLSID\$clsid",
    "HKLM:\SOFTWARE\Classes\WOW6432Node\CLSID\$clsid"
)) {
    if (Test-Path $k) {
        try { Remove-Item $k -Recurse -Force; Log "removed $k" } catch { Log "failed to remove ${k}: $($_.Exception.Message)" }
    }
}

if (Test-Path $Dest) {
    try {
        Remove-Item $Dest -Recurse -Force
        Log 'removed install dir'
    } catch {
        # DLL 仍被占用时先重命名，等下次登录后由系统清理
        Get-ChildItem $Dest -Filter *.dll -ErrorAction SilentlyContinue | ForEach-Object {
            try { Move-Item $_.FullName ($_.FullName + '.' + (Get-Date -Format 'yyyyMMddHHmmss') + '.old') -Force } catch { }
        }
        try { Remove-Item $Dest -Recurse -Force -ErrorAction Stop } catch { Log "dir still locked: $($_.Exception.Message)" }
    }
}

Start-Process "$env:WINDIR\System32\ctfmon.exe" | Out-Null
Log 'DONE'
Write-Host '已卸载系统输入法。用户词频仍保留在 %APPDATA%\JiJianPinyin。'
