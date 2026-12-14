// 本地验证：普通 Win32 窗口 + 标准 EDIT 控件（大多数传统程序用的就是这套），
// 模拟按键，验证输入法能否组字、弹候选窗并上屏中文。
#include <windows.h>
#include <msctf.h>
#include <cstdio>

static const CLSID kClsid = {
    0x9c2f9e2a, 0x6c3b, 0x4f57, {0x9e, 0x3a, 0x3c, 0x7d, 0x1b, 0x2a, 0x5e, 0x01}};
static const GUID kProfile = {
    0x6e3d2a44, 0x8b41, 0x4c7e, {0xa1, 0xf2, 0x5d, 0x9b, 0x0c, 0x3e, 0x7a, 0x12}};

typedef HRESULT(WINAPI* PFN_CreateThreadMgr)(ITfThreadMgr**);

static HWND g_edit = nullptr;
static int g_stage = 0;
static bool g_pass = false;

static BOOL CALLBACK EnumCandProc(HWND hwnd, LPARAM lp) {
    wchar_t cls[64] = {0};
    GetClassNameW(hwnd, cls, 64);
    if (wcscmp(cls, L"JiJianPinyinCandWnd") == 0) {
        DWORD pid = 0;
        GetWindowThreadProcessId(hwnd, &pid);
        if (pid == GetCurrentProcessId()) {
            *reinterpret_cast<HWND*>(lp) = hwnd;
            return FALSE;
        }
    }
    return TRUE;
}

static void SendKey(WORD vk) {
    INPUT in[2] = {};
    in[0].type = INPUT_KEYBOARD;
    in[0].ki.wVk = vk;
    in[1] = in[0];
    in[1].ki.dwFlags = KEYEVENTF_KEYUP;
    SendInput(2, in, sizeof(INPUT));
    Sleep(60);
}

static void DumpEditText(const wchar_t* tag) {
    wchar_t buf[512] = {0};
    SendMessageW(g_edit, WM_GETTEXT, 512, reinterpret_cast<LPARAM>(buf));
    wprintf(L"%s: [%ls]\n", tag, buf);
}

static LRESULT CALLBACK WndProc(HWND hwnd, UINT msg, WPARAM wp, LPARAM lp) {
    switch (msg) {
        case WM_TIMER:
            KillTimer(hwnd, 1);
            if (g_stage == 0) {
                g_stage = 1;
                SendKey('N');
                SendKey('I');
                SendKey('H');
                SendKey('A');
                SendKey('O');
                SetTimer(hwnd, 1, 800, nullptr);
            } else if (g_stage == 1) {
                g_stage = 2;
                HWND cand = nullptr;
                EnumWindows(EnumCandProc, reinterpret_cast<LPARAM>(&cand));
                wprintf(L"candidate window=%p visible=%d\n", (void*)cand,
                        cand ? (IsWindowVisible(cand) ? 1 : 0) : 0);
                DumpEditText(L"composing text");
                SendKey(VK_SPACE);
                SetTimer(hwnd, 1, 800, nullptr);
            } else {
                DumpEditText(L"after space");
                wchar_t buf[512] = {0};
                SendMessageW(g_edit, WM_GETTEXT, 512, reinterpret_cast<LPARAM>(buf));
                g_pass = (wcscmp(buf, L"你好") == 0);
                PostQuitMessage(0);
            }
            return 0;
        case WM_DESTROY:
            PostQuitMessage(0);
            return 0;
        default:
            return DefWindowProcW(hwnd, msg, wp, lp);
    }
}

int wmain() {
    CoInitializeEx(nullptr, COINIT_APARTMENTTHREADED);

    HMODULE msctf = LoadLibraryW(L"msctf.dll");
    auto create = reinterpret_cast<PFN_CreateThreadMgr>(GetProcAddress(msctf, "TF_CreateThreadMgr"));
    ITfThreadMgr* tm = nullptr;
    if (!create || FAILED(create(&tm))) {
        wprintf(L"FAIL: thread manager\n");
        return 1;
    }
    TfClientId tid = 0;
    tm->Activate(&tid);

    ITfInputProcessorProfiles* profiles = nullptr;
    HRESULT hr = CoCreateInstance(CLSID_TF_InputProcessorProfiles, nullptr, CLSCTX_INPROC_SERVER,
                                  IID_ITfInputProcessorProfiles, (void**)&profiles);
    if (FAILED(hr)) {
        wprintf(L"FAIL: profiles 0x%08X\n", (unsigned)hr);
        return 1;
    }

    WNDCLASSEXW wc = {};
    wc.cbSize = sizeof(wc);
    wc.lpfnWndProc = WndProc;
    wc.hInstance = GetModuleHandleW(nullptr);
    wc.hCursor = LoadCursorW(nullptr, IDC_ARROW);
    wc.lpszClassName = L"JiJianPinyinEditTest";
    RegisterClassExW(&wc);

    HWND hwnd = CreateWindowExW(0, wc.lpszClassName, L"极简拼音 EDIT 控件测试", WS_OVERLAPPEDWINDOW,
                                100, 100, 640, 260, nullptr, nullptr, wc.hInstance, nullptr);
    g_edit = CreateWindowExW(WS_EX_CLIENTEDGE, L"EDIT", L"",
                             WS_CHILD | WS_VISIBLE | WS_VSCROLL | ES_MULTILINE | ES_AUTOVSCROLL,
                             10, 10, 600, 180, hwnd, nullptr, wc.hInstance, nullptr);
    if (!hwnd || !g_edit) {
        wprintf(L"FAIL: window\n");
        return 1;
    }
    ShowWindow(hwnd, SW_SHOW);
    UpdateWindow(hwnd);
    HWND fg = GetForegroundWindow();
    DWORD fgTid = fg ? GetWindowThreadProcessId(fg, nullptr) : 0;
    DWORD myTid = GetCurrentThreadId();
    if (fgTid && fgTid != myTid) AttachThreadInput(myTid, fgTid, TRUE);
    SetForegroundWindow(hwnd);
    BringWindowToTop(hwnd);
    if (fgTid && fgTid != myTid) AttachThreadInput(myTid, fgTid, FALSE);
    SetActiveWindow(hwnd);
    SetFocus(g_edit);
    hr = profiles->ActivateLanguageProfile(kClsid, 0x0804, kProfile);
    wprintf(L"activate profile -> 0x%08X\n", (unsigned)hr);
    SetTimer(hwnd, 1, 1200, nullptr);

    MSG msg;
    while (GetMessage(&msg, nullptr, 0, 0)) {
        TranslateMessage(&msg);
        DispatchMessage(&msg);
    }

    profiles->Release();
    tm->Deactivate();
    tm->Release();
    CoUninitialize();

    wprintf(L"%s\n", g_pass ? L"EDIT TEST PASSED" : L"EDIT TEST FAILED");
    return g_pass ? 0 : 1;
}
