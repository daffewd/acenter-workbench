# 极简拼音：安装并注册到系统（需管理员）
$ErrorActionPreference = 'Stop'
$Trace = Join-Path $env:TEMP 'jijian_ime_install.log'
function Log([string]$m) { "$(Get-Date -Format 'HH:mm:ss') $m" | Out-File -FilePath $Trace -Append -Encoding utf8 }

$IsAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
Log "start admin=$IsAdmin script=$PSCommandPath cwd=$((Get-Location).Path)"

if (-not $IsAdmin) {
    Log 'not admin, relaunching elevated'
    Start-Process powershell -Verb RunAs -ArgumentList @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$PSCommandPath`"")
    exit 0
}

try {
    $Root = $PSScriptRoot
    if (-not $Root) { $Root = Split-Path -Parent $MyInvocation.MyCommand.Path }
    Log "root=$Root"

    $Dest = Join-Path $env:LOCALAPPDATA 'JiJianPinyin'
    $Build = Join-Path $Root 'build'
    Log "dest=$Dest"

    $files = @(
        @{ Src = Join-Path $Build 'PinyinTip.x64.dll'; Dst = Join-Path $Dest 'PinyinTip.x64.dll' },
        @{ Src = Join-Path $Build 'PinyinTip.x86.dll'; Dst = Join-Path $Dest 'PinyinTip.x86.dll' },
        @{ Src = Join-Path $Root 'dict\dict.bin'; Dst = Join-Path $Dest 'dict.bin' }
    )
    foreach ($f in $files) {
        if (-not (Test-Path -LiteralPath $f.Src)) { throw "missing build output: $($f.Src)" }
    }

    New-Item -ItemType Directory -Force -Path $Dest | Out-Null

    # 先重命名旧文件（DLL 可能被宿主进程加载），再写入新文件
    $x64Src = Join-Path $Build 'PinyinTip.x64.dll'
    $x86Src = Join-Path $Build 'PinyinTip.x86.dll'
    $dictSrc = Join-Path $Root 'dict\dict.bin'
    $x64Dst = Join-Path $Dest 'PinyinTip.x64.dll'
    $x86Dst = Join-Path $Dest 'PinyinTip.x86.dll'
    $dictDst = Join-Path $Dest 'dict.bin'

    function Install-File([string]$src, [string]$dst) {
        $bak = $dst + '.' + (Get-Date -Format 'yyyyMMddHHmmss') + '.old'
        if (Test-Path -LiteralPath $dst) {
            try { Move-Item -LiteralPath $dst -Destination $bak -Force } catch { }
        }
        Copy-Item -LiteralPath $src -Destination $dst -Force
        Log "installed $dst"
    }

    Install-File $x64Src $x64Dst
    Install-File $x86Src $x86Dst
    Install-File $dictSrc $dictDst
    $p64 = Start-Process "$env:WINDIR\System32\regsvr32.exe" -ArgumentList @('/s', "`"$(Join-Path $Dest 'PinyinTip.x64.dll')`"") -Wait -PassThru
    Log "regsvr32 x64 exit=$($p64.ExitCode)"
    if ($p64.ExitCode -ne 0) { throw "regsvr32 x64 failed: $($p64.ExitCode)" }

    $p86 = Start-Process "$env:WINDIR\SysWOW64\regsvr32.exe" -ArgumentList @('/s', "`"$(Join-Path $Dest 'PinyinTip.x86.dll')`"") -Wait -PassThru
    Log "regsvr32 x86 exit=$($p86.ExitCode)"
    if ($p86.ExitCode -ne 0) { throw "regsvr32 x86 failed: $($p86.ExitCode)" }

    $clsid = '{9C2F9E2A-6C3B-4F57-9E3A-3C7D1B2A5E01}'
    $profile = '{6E3D2A44-8B41-4C7E-A1F2-5D9B0C3E7A12}'
    $clsidKey = "HKLM:\SOFTWARE\Classes\CLSID\$clsid\InprocServer32"
    $profileKey = "HKLM:\SOFTWARE\Microsoft\CTF\TIP\$clsid\LanguageProfile\0x00000804\$profile"

    if (-not (Test-Path $clsidKey)) { throw "CLSID registration missing: $clsidKey" }
    if (-not (Test-Path $profileKey)) { throw "language profile missing: $profileKey" }
    Log 'registry verified'

    Get-Process ctfmon -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
    Start-Sleep -Milliseconds 500
    Start-Process "$env:WINDIR\System32\ctfmon.exe" | Out-Null
    Log 'ctfmon restarted'
    Log 'DONE'
} catch {
    Log "ERROR: $($_.Exception.Message)"
    Log $_.ScriptStackTrace
    exit 1
}
