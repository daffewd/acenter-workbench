// 本地端到端验证：不直接调用 ImeToAsciiEx，而是
// LoadKeyboardLayout -> 自己的窗口 -> TranslateMessage 交给系统去派发 IME，
// 完全复现传统应用（含 Chrome）使用 IMM32 输入法的路径。
// 只操作本进程自己创建的窗口，不向任何其他程序发送输入。
#include <windows.h>
#include <imm.h>
#include <cstdio>
#include <string>

static HWND g_main = nullptr;
static HWND g_edit = nullptr;
static HIMC g_imc = nullptr;
static std::wstring g_committed;
static std::wstring g_composition;
static int g_candDark = -1;
static int g_stage = 0;
static int g_setContextCount = 0;

static std::wstring ReadCompStr(DWORD kind) {
    wchar_t buf[256] = {0};
    LONG n = ImmGetCompositionStringW(g_imc, kind, buf, sizeof(buf) - sizeof(wchar_t));
    if (n <= 0) return L"";
    buf[n / sizeof(wchar_t)] = 0;
    return buf;
}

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
                g_committed += res;
                AppendToEdit(res);
            }
            if (lp & GCS_COMPSTR) g_composition = ReadCompStr(GCS_COMPSTR);
            return 0;
        }
        case WM_IME_ENDCOMPOSITION:
            g_composition.clear();
            return 0;
        case WM_IME_SETCONTEXT:
            ++g_setContextCount;
            return DefWindowProcW(hwnd, msg, wp, lp);
        default:
            return DefWindowProcW(hwnd, msg, wp, lp);
    }
}

static void TypeKey(UINT vk) {
    const LPARAM lparam = (LPARAM)(1 | (MapVirtualKeyW(vk, MAPVK_VK_TO_VSC) << 16));
    PostMessageW(g_main, WM_KEYDOWN, vk, lparam);
    PostMessageW(g_main, WM_KEYUP, vk, lparam | (LPARAM)(3u << 30));
}

int wmain() {
    HKL hkl = LoadKeyboardLayoutW(L"E0D00804", KLF_ACTIVATE | KLF_SETFORPROCESS);
    if (!hkl) {
        wprintf(L"FAIL: LoadKeyboardLayout(E0D00804) err=%lu\n", GetLastError());
        return 1;
    }
    wprintf(L"LoadKeyboardLayout -> HKL=0x%p\n", (void*)hkl);

    WNDCLASSEXW wc = {};
    wc.cbSize = sizeof(wc);
    wc.lpfnWndProc = WndProc;
    wc.hInstance = GetModuleHandleW(nullptr);
    wc.hCursor = LoadCursorW(nullptr, IDC_ARROW);
    wc.lpszClassName = L"JiJianImmSysTest";
    RegisterClassExW(&wc);

    g_main = CreateWindowExW(0, wc.lpszClassName, L"极简拼音 系统链路测试", WS_OVERLAPPEDWINDOW,
                             140, 140, 700, 300, nullptr, nullptr, wc.hInstance, nullptr);
    g_edit = CreateWindowExW(WS_EX_CLIENTEDGE, L"EDIT", L"",
                             WS_CHILD | WS_VISIBLE | WS_VSCROLL | ES_MULTILINE | ES_AUTOVSCROLL,
                             10, 10, 660, 220, g_main, nullptr, wc.hInstance, nullptr);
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
    wchar_t imeFile[MAX_PATH] = {0};
    ImmGetIMEFileNameW(hkl, imeFile, MAX_PATH);
    wprintf(L"IME 文件 = [%ls]\n", imeFile);
    if (wcscmp(imeFile, L"JiJianPinyin.ime") != 0) {
        wprintf(L"FAIL: 系统没有把该布局绑定到我们的输入法\n");
        return 1;
    }
    ImmSetOpenStatus(g_imc, TRUE);
    wprintf(L"open=%d setcontext=%d\n", ImmGetOpenStatus(g_imc) ? 1 : 0, g_setContextCount);
    ActivateKeyboardLayout(hkl, KLF_SETFORPROCESS);
    Sleep(200);
    wprintf(L"act=%d setcontext=%d\n", (int)(GetKeyboardLayout(0) == hkl), g_setContextCount);

    wprintf(L"[1] 输入 nihao\n");
    const UINT keys[] = {'N', 'I', 'H', 'A', 'O'};
    for (UINT vk : keys) TypeKey(vk);
    Sleep(400);
    int cw = 0, ch = 0;
    int dark = CandTextPixels(FindCandWindow(), &cw, &ch);
    wprintf(L"  comp=[%ls] 候选窗 size=%dx%d textPixels=%d\n", g_composition.c_str(), cw, ch, dark);
    g_candDark = dark;

    wprintf(L"[2] 空格上屏\n");
    TypeKey(VK_SPACE);
    Sleep(400);

    wchar_t buf[512] = {0};
    SendMessageW(g_edit, WM_GETTEXT, 512, reinterpret_cast<LPARAM>(buf));
    wprintf(L"  final=[%ls] candVisible=%d\n", buf, FindCandWindow() && IsWindowVisible(FindCandWindow()) ? 1 : 0);

    bool pass = (wcscmp(buf, L"你好") == 0) && g_candDark > 50;
    if (g_candDark <= 50) wprintf(L"  FAIL: 候选窗没有画出文字\n");
    if (wcscmp(buf, L"你好") != 0) wprintf(L"  FAIL: 上屏内容不对\n");

    ImmReleaseContext(g_main, g_imc);
    wprintf(L"%s\n", pass ? L"IMM SYSTEM TEST PASSED" : L"IMM SYSTEM TEST FAILED");
    return pass ? 0 : 1;
}
