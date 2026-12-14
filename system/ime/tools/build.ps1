# 构建极简拼音输入法（x64 + x86）与词典引擎测试
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$VC = 'C:\Program Files (x86)\Microsoft Visual Studio\2019\BuildTools\VC'
$MSVC = Join-Path $VC 'Tools\MSVC\14.29.30133'
$SDK = 'C:\Program Files (x86)\Windows Kits\10'
$SDKVer = '10.0.22621.0'

function Setup-Env([string]$arch) {
    $hostDir = if ($arch -eq 'x64') { 'Hostx64\x64' } else { 'Hostx86\x86' }
    $env:PATH = (Join-Path $MSVC "bin\$hostDir") + ';' + $env:PATH
    $env:INCLUDE = @(
        (Join-Path $MSVC 'include'),
        (Join-Path $SDK "Include\$SDKVer\ucrt"),
        (Join-Path $SDK "Include\$SDKVer\um"),
        (Join-Path $SDK "Include\$SDKVer\shared"),
        (Join-Path $SDK "Include\$SDKVer\winrt")
    ) -join ';'
    $env:LIB = @(
        (Join-Path $MSVC "lib\$arch"),
        (Join-Path $SDK "Lib\$SDKVer\ucrt\$arch"),
        (Join-Path $SDK "Lib\$SDKVer\um\$arch")
    ) -join ';'
    return (Join-Path $MSVC "bin\$hostDir\cl.exe")
}

$Build = Join-Path $Root 'build'
New-Item -ItemType Directory -Force -Path $Build, (Join-Path $Build 'obj-x64'), (Join-Path $Build 'obj-x86') | Out-Null

$srcs = @(Get-ChildItem (Join-Path $Root 'src') -Filter *.cpp | ForEach-Object { $_.FullName })

foreach ($arch in @('x64', 'x86')) {
    $cl = Setup-Env $arch
    $objDir = Join-Path $Build "obj-$arch"
    Write-Host "[$arch] compiling..."
    & $cl /nologo /c /utf-8 /std:c++17 /EHsc /MT /O2 /W4 /DUNICODE /D_UNICODE /I (Join-Path $Root 'src') @srcs /Fo"$objDir\"
    if ($LASTEXITCODE -ne 0) { throw "cl failed for $arch" }

    $objs = @(Get-ChildItem $objDir -Filter *.obj | ForEach-Object { $_.FullName })
    $dll = Join-Path $Build "PinyinTip.$arch.dll"
    $def = Join-Path $Root 'src\PinyinTip.def'
    Write-Host "[$arch] linking..."
    & (Join-Path (Split-Path $cl) 'link.exe') /nologo /DLL /OUT:$dll /DEF:$def @objs ole32.lib oleaut32.lib uuid.lib user32.lib gdi32.lib shlwapi.lib advapi32.lib shell32.lib
    if ($LASTEXITCODE -ne 0) { throw "link failed for $arch" }
}

# IMM32 输入法（面向 Chromium 等不派发 TSF 按键的程序）
foreach ($arch in @('x64', 'x86')) {
    $cl = Setup-Env $arch
    $objDir = Join-Path $Build "obj-imm-$arch"
    New-Item -ItemType Directory -Force -Path $objDir | Out-Null
    Write-Host "[$arch] compiling IMM32 ime..."
    & $cl /nologo /c /utf-8 /std:c++17 /EHsc /MT /O2 /W4 /DUNICODE /D_UNICODE /I (Join-Path $Root 'src') (Join-Path $Root 'src\imm\imm_ime.cpp') (Join-Path $Root 'src\Dictionary.cpp') /Fo"$objDir\"
    if ($LASTEXITCODE -ne 0) { throw "imm cl failed for $arch" }

    $objs = @(Get-ChildItem $objDir -Filter *.obj | ForEach-Object { $_.FullName })
    $rcTool = Join-Path $SDK "bin\$SDKVer\$arch\rc.exe"
    $res = Join-Path $objDir 'imm_ime.res'
    & $rcTool /nologo /fo $res (Join-Path $Root 'src\imm\imm_ime.rc')
    if ($LASTEXITCODE -ne 0) { throw "rc failed for $arch" }
    $objs += $res
    $ime = Join-Path $Build "JiJianPinyin.$arch.ime"
    Write-Host "[$arch] linking $ime"
    $def = Join-Path $Root 'src\imm\imm_ime.def'
    & (Join-Path (Split-Path $cl) 'link.exe') /nologo /DLL /OUT:$ime "/DEF:$def" @objs imm32.lib user32.lib gdi32.lib advapi32.lib shell32.lib
    if ($LASTEXITCODE -ne 0) { throw "imm link failed for $arch" }
}

$cl = Setup-Env 'x64'
Write-Host '[test] building imm_test.exe...'
& $cl /nologo /utf-8 /std:c++17 /EHsc /MT /O2 /DUNICODE /D_UNICODE (Join-Path $Root 'tests\imm_test.cpp') /Fe:"$Build\imm_test.exe" imm32.lib user32.lib gdi32.lib advapi32.lib
if ($LASTEXITCODE -ne 0) { throw 'imm_test build failed' }

Write-Host '[test] building imm_live_test.exe...'
& $cl /nologo /utf-8 /std:c++17 /EHsc /MT /O2 /DUNICODE /D_UNICODE (Join-Path $Root 'tests\imm_live_test.cpp') /Fe:"$Build\imm_live_test.exe" imm32.lib user32.lib advapi32.lib
if ($LASTEXITCODE -ne 0) { throw 'imm_live_test build failed' }

Write-Host '[test] building engine_test.exe...'
& $cl /nologo /utf-8 /std:c++17 /EHsc /MT /O2 /I (Join-Path $Root 'src') (Join-Path $Root 'tests\engine_test.cpp') (Join-Path $Root 'src\Dictionary.cpp') /Fe:"$Build\engine_test.exe" user32.lib advapi32.lib
if ($LASTEXITCODE -ne 0) { throw 'engine_test build failed' }

Write-Host '[test] building tip_activate_test.exe...'
& $cl /nologo /utf-8 /std:c++17 /EHsc /MT /O2 /I (Join-Path $Root 'src') (Join-Path $Root 'tests\activation_test.cpp') /Fe:"$Build\tip_activate_test.exe" ole32.lib uuid.lib oleaut32.lib user32.lib advapi32.lib
if ($LASTEXITCODE -ne 0) { throw 'activation_test build failed' }

Write-Host '[test] building typing_test.exe...'
& $cl /nologo /utf-8 /std:c++17 /EHsc /MT /O2 /DUNICODE /D_UNICODE /I (Join-Path $Root 'src') (Join-Path $Root 'tests\typing_test.cpp') /Fe:"$Build\typing_test.exe" ole32.lib uuid.lib oleaut32.lib user32.lib advapi32.lib
if ($LASTEXITCODE -ne 0) { throw 'typing_test build failed' }

Write-Host '[test] building edit_test.exe...'
& $cl /nologo /utf-8 /std:c++17 /EHsc /MT /O2 /DUNICODE /D_UNICODE /I (Join-Path $Root 'src') (Join-Path $Root 'tests\edit_test.cpp') /Fe:"$Build\edit_test.exe" ole32.lib uuid.lib oleaut32.lib user32.lib advapi32.lib
if ($LASTEXITCODE -ne 0) { throw 'edit_test build failed' }

$cl86 = Setup-Env 'x86'
Write-Host '[test] building imm_test32.exe...'
& $cl86 /nologo /utf-8 /std:c++17 /EHsc /MT /O2 /DUNICODE /D_UNICODE (Join-Path $Root 'tests\imm_test.cpp') /Fe:"$Build\imm_test32.exe" imm32.lib user32.lib gdi32.lib advapi32.lib
if ($LASTEXITCODE -ne 0) { throw 'imm_test32 build failed' }

$dictSrc = Join-Path $Root 'dict\dict.bin'
if (-not (Test-Path $dictSrc)) { throw "missing dict: $dictSrc" }
Copy-Item -LiteralPath $dictSrc -Destination (Join-Path $Build 'dict.bin') -Force
Write-Host '[dict] dict.bin copied'
Write-Host ''
Write-Host 'BUILD OK:'
Get-ChildItem $Build -Filter 'PinyinTip.*.dll' | ForEach-Object { Write-Host ('  ' + $_.FullName) }
Get-ChildItem $Build -Filter 'engine_test.exe' | ForEach-Object { Write-Host ('  ' + $_.FullName) }
