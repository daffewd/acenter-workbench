# 极简拼音 · 桌面版安装（免管理员）
# 复制程序到 %LOCALAPPDATA%\JiJianPinyin，创建桌面/开始菜单快捷方式，并加入开机启动
$ErrorActionPreference = 'Stop'

$Root = $PSScriptRoot
if (-not $Root) { $Root = Split-Path -Parent $MyInvocation.MyCommand.Path }
$Build = Join-Path (Split-Path -Parent $Root) 'build'
$Exe = Join-Path $Build 'JiJianPinyin.exe'
$Dict = Join-Path $Build 'dict.bin'

foreach ($f in @($Exe, $Dict)) {
    if (-not (Test-Path -LiteralPath $f)) { throw "缺少构建产物：$f（请先运行 tools\build.ps1）" }
}

$Dest = Join-Path $env:LOCALAPPDATA 'JiJianPinyin'
New-Item -ItemType Directory -Force -Path $Dest | Out-Null

Get-Process JiJianPinyin -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
Start-Sleep -Milliseconds 300

Copy-Item -LiteralPath $Exe -Destination (Join-Path $Dest 'JiJianPinyin.exe') -Force
Copy-Item -LiteralPath $Dict -Destination (Join-Path $Dest 'dict.bin') -Force
Write-Host "已复制到 $Dest"

$target = Join-Path $Dest 'JiJianPinyin.exe'
$shell = New-Object -ComObject WScript.Shell

$links = @(
    (Join-Path ([Environment]::GetFolderPath('Desktop')) '极简拼音.lnk'),
    (Join-Path ([Environment]::GetFolderPath('Programs')) '极简拼音.lnk')
)
foreach ($lnk in $links) {
    $s = $shell.CreateShortcut($lnk)
    $s.TargetPath = $target
    $s.WorkingDirectory = $Dest
    $s.IconLocation = "$target,0"
    $s.Description = '极简拼音 · 独立输入条'
    $s.Save()
    Write-Host "已创建快捷方式 $lnk"
}

$runKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run'
New-Item -Path $runKey -Force | Out-Null
Set-ItemProperty -Path $runKey -Name 'JiJianPinyin' -Value "`"$target`" --autostart"
Write-Host '已加入开机启动（HKCU Run）'

Start-Process -FilePath $target
Write-Host ''
Write-Host '安装完成。'
Write-Host '用法：按 Ctrl+Alt+Space 唤出输入条，输入拼音，空格或数字选词上屏，Esc 关闭。'
Write-Host '托盘图标右键可显示输入条或退出。'
