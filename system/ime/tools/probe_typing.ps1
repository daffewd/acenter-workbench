# Foreground typing probe: bring a target window to front and send keys.
# Used to verify whether the IME actually receives key events in a real app.
param(
    [Parameter(Mandatory = $true)][string]$Exe,
    [string]$AppArgs = '',
    [string]$Keys = 'nihao',
    [int]$WaitMs = 2500,
    [switch]$ClickCenter
)

Add-Type @'
using System;
using System.Runtime.InteropServices;
public class Probe {
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
    [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr h, IntPtr p);
    [DllImport("user32.dll")] public static extern bool AttachThreadInput(uint a, uint b, bool f);
    [DllImport("kernel32.dll")] public static extern uint GetCurrentThreadId();
    [DllImport("user32.dll")] public static extern bool BringWindowToTop(IntPtr h);
    [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr h, int cmd);
    [DllImport("user32.dll")] public static extern void keybd_event(byte vk, byte scan, uint flags, UIntPtr extra);
    [DllImport("user32.dll")] public static extern bool SetCursorPos(int x, int y);
    [DllImport("user32.dll")] public static extern void mouse_event(uint flags, uint dx, uint dy, uint data, UIntPtr extra);
    [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out RECT r);
    [StructLayout(LayoutKind.Sequential)] public struct RECT { public int Left, Top, Right, Bottom; }
}
'@

$proc = if ($AppArgs) { Start-Process -FilePath $Exe -ArgumentList $AppArgs -PassThru } else { Start-Process -FilePath $Exe -PassThru }
Start-Sleep -Milliseconds $WaitMs
$hwnd = (Get-Process -Id $proc.Id).MainWindowHandle
"pid=$($proc.Id) hwnd=$hwnd"
if ($hwnd -eq [IntPtr]::Zero) { "NO WINDOW"; exit 1 }

[Probe]::ShowWindow($hwnd, 9) | Out-Null
$fg = [Probe]::GetForegroundWindow()
$fgTid = [Probe]::GetWindowThreadProcessId($fg, [IntPtr]::Zero)
$myTid = [Probe]::GetCurrentThreadId()
[Probe]::AttachThreadInput($myTid, $fgTid, $true) | Out-Null
[Probe]::SetForegroundWindow($hwnd) | Out-Null
[Probe]::BringWindowToTop($hwnd) | Out-Null
[Probe]::AttachThreadInput($myTid, $fgTid, $false) | Out-Null
Start-Sleep -Milliseconds 600

if ($ClickCenter) {
    $r = New-Object Probe+RECT
    [Probe]::GetWindowRect($hwnd, [ref]$r) | Out-Null
    $cx = [int](($r.Left + $r.Right) / 2)
    $cy = [int](($r.Top + $r.Bottom) / 2)
    "click at $cx,$cy"
    [Probe]::SetCursorPos($cx, $cy) | Out-Null
    [Probe]::mouse_event(0x0002, 0, 0, 0, [UIntPtr]::Zero)
    [Probe]::mouse_event(0x0004, 0, 0, 0, [UIntPtr]::Zero)
    Start-Sleep -Milliseconds 400
}

"foreground_ok=" + ([Probe]::GetForegroundWindow() -eq $hwnd)

foreach ($ch in $Keys.ToCharArray()) {
    $vk = [byte][char]([string]$ch).ToUpper()
    [Probe]::keybd_event($vk, 0, 0, [UIntPtr]::Zero)
    Start-Sleep -Milliseconds 60
    [Probe]::keybd_event($vk, 0, 2, [UIntPtr]::Zero)
    Start-Sleep -Milliseconds 60
}
Start-Sleep -Milliseconds 800
"sent=$Keys"

$log = Join-Path $env:TEMP 'jijian_ime_tip.log'
if (Test-Path $log) {
    "--- log tail ---"
    Get-Content $log | Select-Object -Last 20
} else {
    'no log'
}
