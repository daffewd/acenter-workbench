# 极简拼音（IMM32 版）：安装为系统键盘布局（需要管理员）
# 装完后按 Win+空格 在输入法列表里选择“极简拼音”。
$ErrorActionPreference = 'Stop'
$Log = Join-Path $env:TEMP 'jijian_ime32_install.log'
function Log([string]$m) { "$(Get-Date -Format 'HH:mm:ss') $m" | Out-File -FilePath $Log -Append -Encoding utf8 }

$IsAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $IsAdmin) {
    Log 'not admin, relaunching elevated'
    Start-Process powershell -Verb RunAs -ArgumentList @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$PSCommandPath`"")
    exit 0
}

try {
    $Root = $PSScriptRoot
    $Build = Join-Path $Root 'build'
    $LayoutText = '极简拼音'
    $x64Ime = Join-Path $Build 'JiJianPinyin.x64.ime'
    $x86Ime = Join-Path $Build 'JiJianPinyin.x86.ime'
    foreach ($f in @($x64Ime, $x86Ime)) {
        if (-not (Test-Path -LiteralPath $f)) { throw "缺少构建产物: $f" }
    }
    Log "admin start root=$Root"

    # 词典放到当前用户目录（输入法按需加载）
    $DictDir = Join-Path $env:LOCALAPPDATA 'JiJianPinyin'
    New-Item -ItemType Directory -Force -Path $DictDir | Out-Null
    Copy-Item -LiteralPath (Join-Path $Root 'dict\dict.bin') -Destination (Join-Path $DictDir 'dict.bin') -Force

    $sysIme = Join-Path $env:WINDIR 'System32\JiJianPinyin.ime'
    Copy-Item -LiteralPath $x64Ime -Destination $sysIme -Force
    Copy-Item -LiteralPath $x86Ime -Destination (Join-Path $env:WINDIR 'SysWOW64\JiJianPinyin.ime') -Force
    Log 'files copied to System32/SysWOW64'

    $layoutId = $null
    try {
        if (-not ('ImmInstallNative' -as [type])) {
            Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class ImmInstallNative {
    [DllImport("imm32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    public static extern IntPtr ImmInstallIME(string imeFileName, string layoutText);
}
'@
        }
        $hkl = [ImmInstallNative]::ImmInstallIME($sysIme, $LayoutText)
        if ($hkl -ne [IntPtr]::Zero) {
            $v = $hkl.ToInt64()
            $layoutId = '{0:X4}{1:X4}' -f (($v -shr 16) -band 0xFFFF), ($v -band 0xFFFF)
            Log "ImmInstallIME ok id=$layoutId"
        } else {
            $err = ([ComponentModel.Win32Exception][Runtime.InteropServices.Marshal]::GetLastWin32Error()).Message
            Log "ImmInstallIME 返回 0: $err"
        }
    } catch {
        Log "ImmInstallIME 异常: $($_.Exception.Message)"
    }

    $base = 'HKLM:\SYSTEM\CurrentControlSet\Control\Keyboard Layouts'
    if (-not $layoutId) {
        foreach ($n in 0xD0..0xF5) {
            $cand = ('E0{0:X2}0804' -f $n)
            if (-not (Test-Path "$base\$cand")) { $layoutId = $cand; break }
        }
        if (-not $layoutId) { throw '找不到空闲的布局 ID' }
        New-Item -Path "$base\$layoutId" -Force | Out-Null
        Set-ItemProperty -Path "$base\$layoutId" -Name 'Layout File' -Value 'KBDUS.DLL'
        Set-ItemProperty -Path "$base\$layoutId" -Name 'Layout Text' -Value $LayoutText
        Set-ItemProperty -Path "$base\$layoutId" -Name 'IME File' -Value 'JiJianPinyin.ime'
        Log "manual register id=$layoutId"
    }

    $src = "$base\$layoutId"
    $dst = "$base\Wow6432Node\$layoutId"
    if (-not (Test-Path $src)) { throw "布局注册项缺失: $src" }
    if (-not (Test-Path $dst)) { New-Item -Path $dst -Force | Out-Null }
    foreach ($name in @('Layout File', 'Layout Text', 'IME File', 'Layout Id', 'Layout Display Name')) {
        $val = (Get-ItemProperty -Path $src -Name $name -ErrorAction SilentlyContinue).$name
        if ($val) { Set-ItemProperty -Path $dst -Name $name -Value $val }
    }
    if (-not (Get-ItemProperty -Path $src -Name 'Layout File' -ErrorAction SilentlyContinue)) {
        Set-ItemProperty -Path $src -Name 'Layout File' -Value 'KBDUS.DLL'
        Set-ItemProperty -Path $dst -Name 'Layout File' -Value 'KBDUS.DLL'
    }
    if (-not (Get-ItemProperty -Path $src -Name 'Layout Text' -ErrorAction SilentlyContinue)) {
        Set-ItemProperty -Path $src -Name 'Layout Text' -Value $LayoutText
        Set-ItemProperty -Path $dst -Name 'Layout Text' -Value $LayoutText
    }
    if (-not (Get-ItemProperty -Path $src -Name 'IME File' -ErrorAction SilentlyContinue)) {
        Set-ItemProperty -Path $src -Name 'IME File' -Value 'JiJianPinyin.ime'
        Set-ItemProperty -Path $dst -Name 'IME File' -Value 'JiJianPinyin.ime'
    }
    Log 'wow6432 mirrored'

    # 让布局出现在当前用户的输入法列表
    $preload = 'HKCU:\Keyboard Layout\Preload'
    if (-not (Test-Path $preload)) { New-Item -Path $preload -Force | Out-Null }
    $props = (Get-ItemProperty -Path $preload).PSObject.Properties
    $exists = $false
    $max = 0
    foreach ($p in $props) {
        if ($p.Name -match '^[0-9]+$') {
            if ([int]$p.Name -gt $max) { $max = [int]$p.Name }
            if (([string]$p.Value).ToUpper() -eq $layoutId) { $exists = $true }
        }
    }
    if (-not $exists) {
        Set-ItemProperty -Path $preload -Name "$($max + 1)" -Value $layoutId.ToLower()
        Log "preload #$($max + 1)=$($layoutId.ToLower())"
    }

    # 之前为 TSF 版改过的默认输入法覆盖，恢复成用户原本的默认
    $ctfKey = 'HKCU:\Software\Microsoft\CTF\Assemblies\0x00000804\{34745C63-B2F0-4784-8B67-5E12C8701A31}'
    if (Test-Path $ctfKey) {
        $cur = (Get-ItemProperty -Path $ctfKey -ErrorAction SilentlyContinue).Default
        if ($cur -eq '{9C2F9E2A-6C3B-4F57-9E3A-3C7D1B2A5E01}') {
            Remove-Item -Path $ctfKey -Recurse -Force
            Log 'CTF 默认输入法覆盖已移除'
        }
    }

    Get-Process ctfmon -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
    Start-Sleep -Milliseconds 400
    Start-Process "$env:WINDIR\System32\ctfmon.exe" | Out-Null
    Log 'DONE'
    Write-Host "安装完成，布局 ID = $layoutId"
    Write-Host "按 Win+空格 切换到“$LayoutText”。"
    Start-Sleep -Seconds 3
} catch {
    Log "ERROR: $($_.Exception.Message)"
    Log $_.ScriptStackTrace
    Write-Host "安装失败：$($_.Exception.Message)"
    Write-Host "详细日志：$Log"
    Start-Sleep -Seconds 8
    exit 1
}
