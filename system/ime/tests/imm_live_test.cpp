// 本地端到端验证：在本进程内激活已安装的 legacy 键盘布局（E0D00804），
// 用真实按键（SendInput）打到本进程自己的 EDIT 控件上，
// 由 imm32 真正加载 JiJianPinyin.ime 走完整 IMM32 流程。
// 全程只用本进程窗口，不涉及任何其他程序。
#include <windows.h>
#include <cstdio>

static HWND g_main = nullptr;
static HWND g_edit = nullptr;
static int g_stage = 0;
static bool g_pass = false;
static bool g_layoutOk = false;

// 安全阀：只有当本进程自己的窗口处于前台时才发按键，
// 绝不让按键漏到用户正在使用的其他程序里。
static bool SendKey(WORD vk) {
    HWND fg = GetForegroundWindow();
    DWORD pid = 0;
    if (fg) GetWindowThreadProcessId(fg, &pid);
    if (pid != GetCurrentProcessId()) {
        wprintf(L"  ABORT: 前台不是本测试窗口，跳过发送按键\n");
        return false;
    }
    INPUT in[2] = {};
    in[0].type = INPUT_KEYBOARD;
    in[0].ki.wVk = vk;
    in[1] = in[0];
    in[1].ki.dwFlags = KEYEVENTF_KEYUP;
    SendInput(2, in, sizeof(INPUT));
    Sleep(80);
    return true;
}

static LRESULT CALLBACK WndProc(HWND hwnd, UINT msg, WPARAM wp, LPARAM lp) {
    if (msg == WM_TIMER) {
        KillTimer(hwnd, 1);
        if (g_stage == 0) {
            g_stage = 1;
            const WORD keys[] = {'N', 'I', 'H', 'A', 'O'};
            for (WORD vk : keys) {
                if (!SendKey(vk)) {
                    g_pass = false;
                    PostQuitMessage(0);
                    return 0;
                }
            }
            SetTimer(hwnd, 1, 600, nullptr);
        } else if (g_stage == 1) {
            g_stage = 2;
            wchar_t pre[512] = {0};
            SendMessageW(g_edit, WM_GETTEXT, 512, (LPARAM)pre);
            wprintf(L"  after letters text=[%ls]\n", pre);
            if (!SendKey(VK_SPACE)) {
                g_pass = false;
                PostQuitMessage(0);
                return 0;
            }
            SetTimer(hwnd, 1, 600, nullptr);
        } else {
            wchar_t buf[512] = {0};
            SendMessageW(g_edit, WM_GETTEXT, 512, (LPARAM)buf);
            wprintf(L"  final text=[%ls]\n", buf);
            g_pass = (wcscmp(buf, L"你好") == 0);
            PostQuitMessage(0);
        }
        return 0;
    }
    return DefWindowProcW(hwnd, msg, wp, lp);
}

int wmain() {
    HKL hkl = LoadKeyboardLayoutW(L"E0D00804", KLF_ACTIVATE | KLF_SETFORPROCESS);
    g_layoutOk = hkl != nullptr;
    wprintf(L"LoadKeyboardLayout E0D00804 -> %p (err=%lu)\n", (void*)hkl, GetLastError());
    if (!hkl) {
        wprintf(L"FAIL: 布局未安装\n");
        return 1;
    }

    WNDCLASSEXW wc = {};
    wc.cbSize = sizeof(wc);
    wc.lpfnWndProc = WndProc;
    wc.hInstance = GetModuleHandleW(nullptr);
    wc.hCursor = LoadCursorW(nullptr, IDC_ARROW);
    wc.lpszClassName = L"JiJianPinyinLiveTest";
    RegisterClassExW(&wc);

    g_main = CreateWindowExW(0, wc.lpszClassName, L"极简拼音 IMM32 端到端测试", WS_OVERLAPPEDWINDOW,
                             150, 150, 660, 280, nullptr, nullptr, wc.hInstance, nullptr);
    g_edit = CreateWindowExW(WS_EX_CLIENTEDGE, L"EDIT", L"",
                             WS_CHILD | WS_VISIBLE | WS_VSCROLL | ES_MULTILINE | ES_AUTOVSCROLL,
                             10, 10, 620, 200, g_main, nullptr, wc.hInstance, nullptr);
    if (!g_main || !g_edit) {
        wprintf(L"FAIL: 创建窗口失败\n");
        return 1;
    }
    ShowWindow(g_main, SW_SHOW);
    UpdateWindow(g_main);
    HWND prev = GetForegroundWindow();
    DWORD prevTid = prev ? GetWindowThreadProcessId(prev, nullptr) : 0;
    DWORD myTid = GetCurrentThreadId();
    if (prevTid && prevTid != myTid) AttachThreadInput(myTid, prevTid, TRUE);
    SetForegroundWindow(g_main);
    BringWindowToTop(g_main);
    if (prevTid && prevTid != myTid) AttachThreadInput(myTid, prevTid, FALSE);
    SetActiveWindow(g_main);
    SetFocus(g_edit);

    SetTimer(g_main, 1, 700, nullptr);
    MSG msg;
    while (GetMessage(&msg, nullptr, 0, 0)) {
        TranslateMessage(&msg);
        DispatchMessage(&msg);
    }

    wprintf(L"%s\n", g_pass ? L"IMM32 LIVE TEST PASSED" : L"IMM32 LIVE TEST FAILED");
    return g_pass ? 0 : 1;
}
