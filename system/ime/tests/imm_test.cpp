// 本地验证：直接加载 JiJianPinyin.ime，模拟 imm32 的调用流程
// （ImeProcessKey -> ImeToAsciiEx -> 分发 TRANSMSG），
// 宿主窗口按传统 legacy IME 应用的方式处理 WM_IME_*（Chrome 的 ImmInput 正是这套），
// 全程只操作本进程自己创建的窗口，不涉及任何其他程序。
#include <windows.h>
#include <imm.h>
#include <immdev.h>
#include <cstdio>
#include <string>

typedef BOOL(WINAPI* PFN_ImeInquire)(LPIMEINFO, LPWSTR, DWORD);
typedef BOOL(WINAPI* PFN_ImeSelect)(HIMC, BOOL);
typedef BOOL(WINAPI* PFN_ImeProcessKey)(HIMC, UINT, LPARAM, const BYTE*);
typedef UINT(WINAPI* PFN_ImeToAsciiEx)(UINT, UINT, const BYTE*, LPTRANSMSGLIST, UINT, HIMC);

static PFN_ImeInquire pImeInquire = nullptr;
static PFN_ImeSelect pImeSelect = nullptr;
static PFN_ImeProcessKey pImeProcessKey = nullptr;
static PFN_ImeToAsciiEx pImeToAsciiEx = nullptr;

static HWND g_main = nullptr;
static HWND g_edit = nullptr;
static HIMC g_imc = nullptr;
static bool g_pass = false;
static int g_stage = 0;
static std::wstring g_committed;
static std::wstring g_composition;
static int g_candDark = -1;

static HWND FindCandWindow() {
    struct Ctx {
        DWORD pid;
        HWND found;
    } ctx = {GetCurrentProcessId(), nullptr};
    EnumWindows(
        [](HWND hwnd, LPARAM lp) -> BOOL {
            Ctx* c = reinterpret_cast<Ctx*>(lp);
            wchar_t cls[64] = {0};
            GetClassNameW(hwnd, cls, 64);
            if (wcscmp(cls, L"JiJianPinyinCand32") == 0) {
                DWORD pid = 0;
                GetWindowThreadProcessId(hwnd, &pid);
                if (pid == c->pid) {
                    c->found = hwnd;
                    return FALSE;
                }
            }
            return TRUE;
        },
        reinterpret_cast<LPARAM>(&ctx));
    return ctx.found;
}

// 截取候选窗在屏幕上的实际像素，统计“深色”（文字）像素数量，
// 用来判断候选窗是否真的画出了字。
static int CandTextPixels(HWND cand, int* outW, int* outH) {
    if (outW) *outW = 0;
    if (outH) *outH = 0;
    if (!cand || !IsWindowVisible(cand)) return -1;
    RECT rc = {};
    GetClientRect(cand, &rc);
    if (rc.right <= 0 || rc.bottom <= 0) return -1;
    if (outW) *outW = rc.right;
    if (outH) *outH = rc.bottom;
    POINT pt = {0, 0};
    ClientToScreen(cand, &pt);
    HDC screen = GetDC(nullptr);
    HDC mem = CreateCompatibleDC(screen);
    HBITMAP bmp = CreateCompatibleBitmap(screen, rc.right, rc.bottom);
    HGDIOBJ old = SelectObject(mem, bmp);
    BitBlt(mem, 0, 0, rc.right, rc.bottom, screen, pt.x, pt.y, SRCCOPY);
    int dark = 0;
    for (int y = 0; y < rc.bottom; ++y) {
        for (int x = 0; x < rc.right; ++x) {
            COLORREF c = GetPixel(mem, x, y);
            if (c == CLR_INVALID) continue;
            if (GetRValue(c) + GetGValue(c) + GetBValue(c) < 240) ++dark;
        }
    }
    SelectObject(mem, old);
    DeleteObject(bmp);
    DeleteDC(mem);
    ReleaseDC(nullptr, screen);
    return dark;
}

static void SendKeyToHost(UINT vk, UINT scan) {
    BYTE ks[256] = {0};
    GetKeyboardState(ks);
    ks[vk] = 0x80;

    if (!pImeProcessKey(g_imc, vk, 1, ks)) {
        wprintf(L"  key %u: not eaten\n", vk);
        return;
    }

    TRANSMSGLIST list = {};
    list.uMsgCount = 4;
    UINT n = pImeToAsciiEx(vk, scan, ks, &list, 0, g_imc);
    wprintf(L"  key %u: eaten, %u msg\n", vk, n);
    for (UINT i = 0; i < list.uMsgCount; ++i) {
        const TRANSMSG& m = list.TransMsg[i];
        SendMessageW(g_main, m.message, m.wParam, m.lParam);
    }
    Sleep(30);
}

static void TypeKey(UINT vk) { SendKeyToHost(vk, MapVirtualKeyW(vk, MAPVK_VK_TO_VSC)); }

static std::wstring ReadCompStr(DWORD kind) {
    wchar_t buf[256] = {0};
    LONG n = ImmGetCompositionStringW(g_imc, kind, buf, sizeof(buf) - sizeof(wchar_t));
    if (n <= 0) return L"";
    buf[n / sizeof(wchar_t)] = 0;
    return buf;
}

static void AppendToEdit(const std::wstring& text) {
    int len = GetWindowTextLengthW(g_edit);
    SendMessageW(g_edit, EM_SETSEL, (WPARAM)len, (LPARAM)len);
    SendMessageW(g_edit, EM_REPLACESEL, FALSE, (LPARAM)text.c_str());
}

static LRESULT CALLBACK WndProc(HWND hwnd, UINT msg, WPARAM wp, LPARAM lp) {
    switch (msg) {
        case WM_IME_STARTCOMPOSITION:
            g_composition.clear();
            return 0;
        case WM_IME_COMPOSITION: {
            if (lp & GCS_RESULTSTR) {
                std::wstring res = ReadCompStr(GCS_RESULTSTR);
                wprintf(L"  host got result=[%ls]\n", res.c_str());
                g_committed += res;
                AppendToEdit(res);
            }
            if (lp & GCS_COMPSTR) {
                g_composition = ReadCompStr(GCS_COMPSTR);
            }
            return 0;
        }
        case WM_IME_ENDCOMPOSITION:
            g_composition.clear();
            return 0;
        case WM_TIMER: {
            KillTimer(hwnd, 1);
            if (g_stage == 0) {
                g_stage = 1;
                wprintf(L"[1] type nihao\n");
                // 像真实应用那样告诉输入法光标位置
                COMPOSITIONFORM cf = {};
                cf.dwStyle = CFS_CANDIDATEPOS;
                cf.ptCurrentPos.x = 24;
                cf.ptCurrentPos.y = 24;
                ImmSetCompositionWindow(g_imc, &cf);
                const UINT keys[] = {'N', 'I', 'H', 'A', 'O'};
                for (UINT vk : keys) TypeKey(vk);
                SetTimer(hwnd, 1, 500, nullptr);
            } else if (g_stage == 1) {
                g_stage = 2;
                int cw = 0, ch = 0;
                int dark = CandTextPixels(FindCandWindow(), &cw, &ch);
                wprintf(L"  comp=[%ls] cand=%p visible=%d size=%dx%d textPixels=%d\n",
                        g_composition.c_str(), (void*)FindCandWindow(),
                        FindCandWindow() && IsWindowVisible(FindCandWindow()) ? 1 : 0, cw, ch,
                        dark);
                g_candDark = dark;
                wchar_t buf[512] = {0};
                SendMessageW(g_edit, WM_GETTEXT, 512, reinterpret_cast<LPARAM>(buf));
                wprintf(L"  host text=[%ls]\n", buf);
                SetTimer(hwnd, 1, 500, nullptr);
            } else if (g_stage == 2) {
                g_stage = 3;
                wprintf(L"[2] space commit\n");
                TypeKey(VK_SPACE);
                SetTimer(hwnd, 1, 500, nullptr);
            } else {
                wchar_t buf[512] = {0};
                SendMessageW(g_edit, WM_GETTEXT, 512, reinterpret_cast<LPARAM>(buf));
                HWND cand = FindCandWindow();
                wprintf(L"  final=[%ls] candVisible=%d comp=[%ls] candTextPixels=%d\n", buf,
                        cand && IsWindowVisible(cand) ? 1 : 0, g_composition.c_str(), g_candDark);
                g_pass = (wcscmp(buf, L"你好") == 0) && g_candDark > 50;
                if (g_candDark <= 50) {
                    wprintf(L"  FAIL: 候选窗没有画出文字（textPixels=%d）\n", g_candDark);
                }
                PostQuitMessage(0);
            }
            return 0;
        }
        default:
            return DefWindowProcW(hwnd, msg, wp, lp);
    }
}

int wmain(int argc, wchar_t** argv) {
    const wchar_t* dll = argc > 1 ? argv[1] : L"JiJianPinyin.x64.ime";
    HMODULE mod = LoadLibraryW(dll);
    if (!mod) {
        wprintf(L"FAIL: load %ls (err=%lu)\n", dll, GetLastError());
        return 1;
    }
    pImeInquire = (PFN_ImeInquire)GetProcAddress(mod, "ImeInquire");
    pImeSelect = (PFN_ImeSelect)GetProcAddress(mod, "ImeSelect");
    pImeProcessKey = (PFN_ImeProcessKey)GetProcAddress(mod, "ImeProcessKey");
    pImeToAsciiEx = (PFN_ImeToAsciiEx)GetProcAddress(mod, "ImeToAsciiEx");
    if (!pImeInquire || !pImeSelect || !pImeProcessKey || !pImeToAsciiEx) {
        wprintf(L"FAIL: 缺少导出函数\n");
        return 1;
    }

    IMEINFO info = {};
    wchar_t uiClass[32] = {0};
    if (!pImeInquire(&info, uiClass, 0)) {
        wprintf(L"FAIL: ImeInquire\n");
        return 1;
    }
    wprintf(L"ImeInquire: uiClass=%ls prop=0x%08X\n", uiClass, (unsigned)info.fdwProperty);

    WNDCLASSEXW wc = {};
    wc.cbSize = sizeof(wc);
    wc.lpfnWndProc = WndProc;
    wc.hInstance = GetModuleHandleW(nullptr);
    wc.hCursor = LoadCursorW(nullptr, IDC_ARROW);
    wc.lpszClassName = L"JiJianPinyinImmTest";
    RegisterClassExW(&wc);

    g_main = CreateWindowExW(0, wc.lpszClassName, L"极简拼音 IMM32 本地测试", WS_OVERLAPPEDWINDOW,
                             120, 120, 660, 280, nullptr, nullptr, wc.hInstance, nullptr);
    g_edit = CreateWindowExW(WS_EX_CLIENTEDGE, L"EDIT", L"",
                             WS_CHILD | WS_VISIBLE | WS_VSCROLL | ES_MULTILINE | ES_AUTOVSCROLL,
                             10, 10, 620, 200, g_main, nullptr, wc.hInstance, nullptr);
    if (!g_main || !g_edit) {
        wprintf(L"FAIL: 创建窗口失败\n");
        return 1;
    }
    ShowWindow(g_main, SW_SHOW);
    UpdateWindow(g_main);
    SetForegroundWindow(g_main);
    SetFocus(g_edit);

    g_imc = ImmGetContext(g_main);
    if (!g_imc) {
        wprintf(L"FAIL: ImmGetContext\n");
        return 1;
    }
    pImeSelect(g_imc, TRUE);
    ImmSetOpenStatus(g_imc, TRUE);
    wprintf(L"open=%d\n", ImmGetOpenStatus(g_imc) ? 1 : 0);

    SetTimer(g_main, 1, 300, nullptr);
    MSG msg;
    while (GetMessage(&msg, nullptr, 0, 0)) {
        TranslateMessage(&msg);
        DispatchMessage(&msg);
    }

    pImeSelect(g_imc, FALSE);
    ImmReleaseContext(g_main, g_imc);

    wprintf(L"%s\n", g_pass ? L"IMM32 TEST PASSED" : L"IMM32 TEST FAILED");
    return g_pass ? 0 : 1;
}

