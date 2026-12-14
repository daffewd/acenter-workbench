# 诊断脚本：验证 Windows 拒绝加载极简拼音 .ime 的原因
# 用法：右键“以管理员身份运行 PowerShell”，然后执行：
#     powershell -NoProfile -ExecutionPolicy Bypass -File <本文件路径>
# 结果写入 %TEMP%\jijian_layout_probe.log
# 脚本只创建 3 个临时布局注册项 + 3 个临时文件，跑完自动删除。
$ErrorActionPreference = 'Stop'
$log = Join-Path $env:TEMP 'jijian_layout_probe.log'
function L([string]$m) { "$(Get-Date -Format 'HH:mm:ss') $m" | Out-File -FilePath $log -Append -Encoding utf8 }

$IsAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $IsAdmin) {
    Write-Host '请用“以管理员身份运行”的 PowerShell 执行本脚本。'
    exit 1
}

Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class LayoutProbe {
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern IntPtr LoadKeyboardLayout(string id, uint flags);
}
'@

$layouts = 'HKLM:\SYSTEM\CurrentControlSet\Control\Keyboard Layouts'
$sys = Join-Path $env:WINDIR 'System32'
$root = Split-Path -Parent $PSScriptRoot
$ourIme = Join-Path $root 'build\JiJianPinyin.x64.ime'

L '=== probe start ==='
if (-not (Test-Path $ourIme)) { throw "缺少 $ourIme" }

# 1) 讯飞原文件（带签名）作为对照
Copy-Item -LiteralPath (Join-Path $sys 'iFlyIME.ime') -Destination (Join-Path $sys 'JjProbeA.ime') -Force
# 2) 讯飞文件去签名（清空 PE 安全目录项）
$bytes = [IO.File]::ReadAllBytes((Join-Path $sys 'iFlyIME.ime'))
$peOff = [BitConverter]::ToInt32($bytes, 0x3C)
$magic = [BitConverter]::ToUInt16($bytes, $peOff + 24)
$ddBase = $peOff + 24 + $(if ($magic -eq 0x20B) { 0x70 } else { 0x60 })
$secOff = $ddBase + 4 * 8
L ("ifly cert dir: rva=" + [BitConverter]::ToInt32($bytes, $secOff) + " size=" + [BitConverter]::ToInt32($bytes, $secOff + 4))
[Array]::Clear($bytes, $secOff, 8)
[IO.File]::WriteAllBytes((Join-Path $sys 'JjProbeB.ime'), $bytes)
# 3) 我们自己的文件
Copy-Item -LiteralPath $ourIme -Destination (Join-Path $sys 'JjProbeC.ime') -Force
L 'files ready'

$cases = @(
    @{ Id = 'E0F10804'; Ime = 'JjProbeA.ime'; Tag = 'ifly-signed  ' },
    @{ Id = 'E0F20804'; Ime = 'JjProbeB.ime'; Tag = 'ifly-unsigned' },
    @{ Id = 'E0F30804'; Ime = 'JjProbeC.ime'; Tag = 'ours         ' }
)
try {
    foreach ($c in $cases) {
        New-Item -Path "$layouts\$($c.Id)" -Force | Out-Null
        Set-ItemProperty -Path "$layouts\$($c.Id)" -Name 'Layout File' -Value 'KBDUS.DLL'
        Set-ItemProperty -Path "$layouts\$($c.Id)" -Name 'Layout Text' -Value ('probe ' + $c.Ime)
        Set-ItemProperty -Path "$layouts\$($c.Id)" -Name 'IME File' -Value $c.Ime
    }
    foreach ($c in $cases) {
        $h = [LayoutProbe]::LoadKeyboardLayout($c.Id, 0)
        $ok = if ($h -eq [IntPtr]::Zero) { 'REJECTED' } else { 'LOADED ' }
        L ("$($c.Tag) -> $ok " + $h.ToInt64().ToString('X'))
    }
} finally {
    foreach ($c in $cases) { Remove-Item -Path "$layouts\$($c.Id)" -Recurse -Force -ErrorAction SilentlyContinue }
    foreach ($n in @('JjProbeA.ime', 'JjProbeB.ime', 'JjProbeC.ime')) {
        Remove-Item -LiteralPath (Join-Path $sys $n) -Force -ErrorAction SilentlyContinue
    }
    L '=== cleaned ==='
}
Write-Host ''
Write-Host "诊断结果（请把这 5 行发我）："
Get-Content $log -Tail 8 | ForEach-Object { Write-Host $_ }
