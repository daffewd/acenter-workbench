# 免管理员部署：把构建产物放到 %LOCALAPPDATA%\JiJianPinyin，并用当前用户 COM 注册指向新 DLL。
# 用途：迭代调试时不必每次弹 UAC（HKCU\Software\Classes 的 CLSID 覆盖 HKLM 的注册）。
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$Build = Join-Path $Root 'build'
$Dest = Join-Path $env:LOCALAPPDATA 'JiJianPinyin'
$Clsid = '{9C2F9E2A-6C3B-4F57-9E3A-3C7D1B2A5E01}'

New-Item -ItemType Directory -Force -Path $Dest | Out-Null

function Install-File([string]$src, [string]$dst) {
    if (-not (Test-Path -LiteralPath $src)) { throw "missing build output: $src" }
    if (Test-Path -LiteralPath $dst) {
        $bak = $dst + '.' + (Get-Date -Format 'HHmmss') + '.old'
        try { Move-Item -LiteralPath $dst -Destination $bak -Force } catch { }
    }
    Copy-Item -LiteralPath $src -Destination $dst -Force
    Write-Host "installed $dst"
}

Install-File (Join-Path $Build 'PinyinTip.x64.dll') (Join-Path $Dest 'PinyinTip.x64.dll')
Install-File (Join-Path $Build 'PinyinTip.x86.dll') (Join-Path $Dest 'PinyinTip.x86.dll')
Install-File (Join-Path $Root 'dict\dict.bin') (Join-Path $Dest 'dict.bin')

function Register-UserCom([string]$base, [string]$dll) {
    $key = "$base\CLSID\$Clsid"
    New-Item -Path $key -Force | Out-Null
    Set-ItemProperty -Path $key -Name '(default)' -Value '极简拼音'
    $inproc = "$key\InprocServer32"
    New-Item -Path $inproc -Force | Out-Null
    Set-ItemProperty -Path $inproc -Name '(default)' -Value $dll
    Set-ItemProperty -Path $inproc -Name 'ThreadingModel' -Value 'Apartment'
    Write-Host "registered $inproc -> $dll"
}

Register-UserCom 'HKCU:\Software\Classes' (Join-Path $Dest 'PinyinTip.x64.dll')
Register-UserCom 'HKCU:\Software\Classes\Wow6432Node' (Join-Path $Dest 'PinyinTip.x86.dll')

# 让新 DLL 生效：重启 ctfmon（输入法框架守护进程）
Get-Process ctfmon -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
Start-Sleep -Milliseconds 400
Start-Process "$env:WINDIR\System32\ctfmon.exe" -ErrorAction SilentlyContinue | Out-Null
Write-Host 'DEPLOY OK'
