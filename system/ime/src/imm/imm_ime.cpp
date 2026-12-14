// 极简拼音 —— 传统 IMM32 输入法（.ime）
// 面向不派发 TSF 按键的程序（Chrome/Electron 等 Chromium 系）。
// 组字：把拼音写进 IMC 的 COMPOSITIONSTRING，由应用内联显示；
// 上屏：把结果串写进 IMC，产生 WM_IME_COMPOSITION(GCS_RESULTSTR)；
// 候选窗：自建 WS_EX_NOACTIVATE 顶层窗口。

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif

#include <windows.h>
#include <windowsx.h>
#include <imm.h>
#include <immdev.h>

#include <algorithm>
#include <cstdarg>
#include <cstdio>
#include <map>
#include <string>
#include <vector>

#include "../../src/Dictionary.h"

namespace {

HINSTANCE g_hInst = nullptr;
bool RegisterUiClass();
const wchar_t kUiClass[] = L"JiJianPinUI";      // ImeInquire 的 UI 窗口类（<=15 字符）
const wchar_t kCandClass[] = L"JiJianPinyinCand32";
const UINT WM_IMM_REPOSITION = WM_APP + 1;
const int kPageSize = 9;
const size_t kMaxInput = 48;

// ---------------------------------------------------------------- 日志
void ImmLog(const char* fmt, ...) {
    wchar_t path[MAX_PATH];
    DWORD n = GetTempPathW(MAX_PATH, path);
    if (n == 0 || n >= MAX_PATH - 32) return;
    wcscat_s(path, L"jijian_ime32.log");
    FILE* fp = nullptr;
    if (_wfopen_s(&fp, path, L"a, ccs=UTF-8") != 0 || !fp) return;
    SYSTEMTIME st;
    GetLocalTime(&st);
    fwprintf(fp, L"[%02d:%02d:%02d.%03d] ", st.wHour, st.wMinute, st.wSecond, st.wMilliseconds);
    va_list ap;
    va_start(ap, fmt);
    char buf[1024];
    vsnprintf_s(buf, sizeof(buf), _TRUNCATE, fmt, ap);
    va_end(ap);
    fwprintf(fp, L"%hs\n", buf);
    fclose(fp);
}

// ---------------------------------------------------------------- 词典
Dictionary g_dict;
bool g_dictTried = false;

std::wstring ModuleDir() {
    wchar_t path[MAX_PATH] = {0};
    if (g_hInst) GetModuleFileNameW(g_hInst, path, MAX_PATH);
    wchar_t* p = wcsrchr(path, L'\\');
    if (p) *p = 0;
    return path;
}

void EnsureDict() {
    if (g_dictTried) return;
    g_dictTried = true;
    std::vector<std::wstring> paths;
    wchar_t env[MAX_PATH] = {0};
    if (GetEnvironmentVariableW(L"JIJIAN_PINYIN_DICT", env, MAX_PATH) > 0) paths.push_back(env);
    wchar_t appdata[MAX_PATH] = {0};
    if (GetEnvironmentVariableW(L"LOCALAPPDATA", appdata, MAX_PATH) > 0) {
        paths.push_back(std::wstring(appdata) + L"\\JiJianPinyin\\dict.bin");
    }
    paths.push_back(ModuleDir() + L"\\dict.bin");
    paths.push_back(ModuleDir() + L"\\dict\\dict.bin");
    for (const auto& p : paths) {
        if (p.empty()) continue;
        if (g_dict.Load(p)) {
            g_dict.LoadUser();
            ImmLog("dict loaded: %ls", p.c_str());
            return;
        }
    }
    ImmLog("dict not found (tried %u paths)", (unsigned)paths.size());
}

// ---------------------------------------------------------------- imm32 API（动态获取）
// 不静态导入 imm32.dll：IME 本身是被 imm32 加载的，静态导入在某些加载路径下会被系统拒绝。
namespace {

struct ImmApi {
    decltype(&ImmLockIMC) LockIMC = nullptr;
    decltype(&ImmUnlockIMC) UnlockIMC = nullptr;
    decltype(&ImmLockIMCC) LockIMCC = nullptr;
    decltype(&ImmUnlockIMCC) UnlockIMCC = nullptr;
    decltype(&ImmCreateIMCC) CreateIMCC = nullptr;
    decltype(&ImmReSizeIMCC) ReSizeIMCC = nullptr;
    decltype(&ImmGetIMCCSize) GetIMCCSize = nullptr;
    decltype(&ImmGetCompositionStringW) GetCompositionString = nullptr;
    decltype(&ImmGetOpenStatus) GetOpenStatus = nullptr;
    decltype(&ImmSetOpenStatus) SetOpenStatus = nullptr;
    bool ok = false;
};

ImmApi g_imm;

bool LoadImmApi() {
    if (g_imm.ok) return true;
    HMODULE mod = GetModuleHandleW(L"imm32.dll");
    if (!mod) mod = LoadLibraryW(L"imm32.dll");
    if (!mod) return false;
    g_imm.LockIMC = (decltype(g_imm.LockIMC))GetProcAddress(mod, "ImmLockIMC");
    g_imm.UnlockIMC = (decltype(g_imm.UnlockIMC))GetProcAddress(mod, "ImmUnlockIMC");
    g_imm.LockIMCC = (decltype(g_imm.LockIMCC))GetProcAddress(mod, "ImmLockIMCC");
    g_imm.UnlockIMCC = (decltype(g_imm.UnlockIMCC))GetProcAddress(mod, "ImmUnlockIMCC");
    g_imm.CreateIMCC = (decltype(g_imm.CreateIMCC))GetProcAddress(mod, "ImmCreateIMCC");
    g_imm.ReSizeIMCC = (decltype(g_imm.ReSizeIMCC))GetProcAddress(mod, "ImmReSizeIMCC");
    g_imm.GetIMCCSize = (decltype(g_imm.GetIMCCSize))GetProcAddress(mod, "ImmGetIMCCSize");
    g_imm.GetCompositionString =
        (decltype(g_imm.GetCompositionString))GetProcAddress(mod, "ImmGetCompositionStringW");
    g_imm.GetOpenStatus = (decltype(g_imm.GetOpenStatus))GetProcAddress(mod, "ImmGetOpenStatus");
    g_imm.SetOpenStatus = (decltype(g_imm.SetOpenStatus))GetProcAddress(mod, "ImmSetOpenStatus");
    g_imm.ok = g_imm.LockIMC && g_imm.UnlockIMC && g_imm.LockIMCC && g_imm.UnlockIMCC &&
               g_imm.CreateIMCC && g_imm.ReSizeIMCC && g_imm.GetIMCCSize &&
               g_imm.GetCompositionString && g_imm.GetOpenStatus && g_imm.SetOpenStatus;
    ImmLog("LoadImmApi ok=%d", g_imm.ok ? 1 : 0);
    return g_imm.ok;
}

}  // namespace

// ---------------------------------------------------------------- 每个输入上下文的组字状态
struct ImeState {
    std::string input;
    std::vector<Candidate> cands;
    int sel = 0;
    bool composing = false;
    bool shiftDown = false;
};

std::map<HIMC, ImeState> g_states;

ImeState& State(HIMC hIMC) {
    auto it = g_states.find(hIMC);
    if (it != g_states.end()) return it->second;
    return g_states[hIMC];
}

// ---------------------------------------------------------------- IMC 写入
// 把组字串与结果串写进 IMC 的 COMPOSITIONSTRING。
bool SetIMCStrings(HIMC hIMC, const std::wstring& comp, const std::wstring& result) {
    PINPUTCONTEXT pIMC = LoadImmApi() ? g_imm.LockIMC(hIMC) : nullptr;
    if (!pIMC) return false;

    const DWORD compBytes = (DWORD)(comp.size() * sizeof(WCHAR));
    const DWORD attrBytes = (DWORD)comp.size();
    const DWORD resBytes = (DWORD)(result.size() * sizeof(WCHAR));
    const DWORD need = (DWORD)sizeof(COMPOSITIONSTRING) + attrBytes + compBytes + sizeof(WCHAR) +
                       resBytes + sizeof(WCHAR) * 2;

    if (!pIMC->hCompStr) {
        pIMC->hCompStr = g_imm.CreateIMCC(need);
    } else if (g_imm.GetIMCCSize(pIMC->hCompStr) < need) {
        HIMCC grown = g_imm.ReSizeIMCC(pIMC->hCompStr, need);
        if (grown) pIMC->hCompStr = grown;
    }

    bool ok = false;
    if (pIMC->hCompStr) {
        const DWORD cap = g_imm.GetIMCCSize(pIMC->hCompStr);
        LPCOMPOSITIONSTRING pCS = (LPCOMPOSITIONSTRING)g_imm.LockIMCC(pIMC->hCompStr);
        if (pCS && cap >= sizeof(COMPOSITIONSTRING)) {
            BYTE* base = reinterpret_cast<BYTE*>(pCS);
            memset(pCS, 0, cap);
            pCS->dwSize = cap;
            DWORD off = (DWORD)sizeof(COMPOSITIONSTRING);
            if (attrBytes && off + attrBytes <= cap) {
                pCS->dwCompAttrLen = attrBytes;
                pCS->dwCompAttrOffset = off;
                memset(base + off, ATTR_INPUT, attrBytes);
                off += attrBytes;
            }
            if (compBytes && off + compBytes + sizeof(WCHAR) <= cap) {
                pCS->dwCompStrLen = compBytes;
                pCS->dwCompStrOffset = off;
                memcpy(base + off, comp.data(), compBytes);
                off += compBytes + sizeof(WCHAR);
            }
            pCS->dwCursorPos = (DWORD)comp.size();
            pCS->dwDeltaStart = 0;
            if (resBytes && off + resBytes <= cap) {
                pCS->dwResultStrLen = resBytes;
                pCS->dwResultStrOffset = off;
                memcpy(base + off, result.data(), resBytes);
            }
            g_imm.UnlockIMCC(pIMC->hCompStr);
            ok = true;
        }
    }
    g_imm.UnlockIMC(hIMC);
    return ok;
}

HWND IMCWindow(HIMC hIMC) {
    HWND hwnd = nullptr;
    PINPUTCONTEXT pIMC = LoadImmApi() ? g_imm.LockIMC(hIMC) : nullptr;
    if (pIMC) {
        hwnd = pIMC->hWnd;
        g_imm.UnlockIMC(hIMC);
    }
    return hwnd;
}

// ---------------------------------------------------------------- 候选窗
struct CandUi {
    HWND hwnd = nullptr;
    HFONT font = nullptr;
    HIMC hIMC = nullptr;
    std::vector<std::wstring> labels;
    std::vector<RECT> rects;
    int sel = 0;
    int dpi = 96;
    int w = 0;
    int h = 0;
    bool visible = false;
};

CandUi g_cand;

void CommitCandidate(HIMC hIMC, int index);
void CandHide();

void CandApplyFont() {
    if (g_cand.font) {
        DeleteObject(g_cand.font);
        g_cand.font = nullptr;
    }
    if (!g_cand.hwnd) return;
    UINT dpi = 96;
    typedef UINT(WINAPI * GetDpiForWindowFn)(HWND);
    HMODULE user32 = GetModuleHandleW(L"user32.dll");
    if (user32) {
        auto fn = reinterpret_cast<GetDpiForWindowFn>(GetProcAddress(user32, "GetDpiForWindow"));
        if (fn) {
            UINT d = fn(g_cand.hwnd);
            if (d >= 72 && d <= 480) dpi = d;
        }
    }
    g_cand.dpi = (int)dpi;
    g_cand.font = CreateFontW(-MulDiv(18, dpi, 96), 0, 0, 0, FW_NORMAL, FALSE, FALSE, FALSE,
                              DEFAULT_CHARSET, OUT_DEFAULT_PRECIS, CLIP_DEFAULT_PRECIS,
                              CLEARTYPE_QUALITY, DEFAULT_PITCH | FF_DONTCARE, L"Microsoft YaHei UI");
}

void CandLayout(HDC hdc) {
    if (!hdc) return;
    HGDIOBJ old = SelectObject(hdc, g_cand.font);
    const int padX = MulDiv(10, g_cand.dpi, 96);
    const int padY = MulDiv(7, g_cand.dpi, 96);
    const int gap = MulDiv(16, g_cand.dpi, 96);
    int x = padX;
    int textH = MulDiv(18, g_cand.dpi, 96);
    g_cand.rects.clear();
    for (size_t i = 0; i < g_cand.labels.size(); ++i) {
        SIZE sz = {0, 0};
        GetTextExtentPoint32W(hdc, g_cand.labels[i].c_str(), (int)g_cand.labels[i].size(), &sz);
        RECT r = {x, padY, x + sz.cx, padY + sz.cy};
        g_cand.rects.push_back(r);
        x += sz.cx + gap;
        if (sz.cy > textH) textH = sz.cy;
    }
    g_cand.w = (g_cand.rects.empty() ? padX * 2 : x - gap + padX);
    g_cand.h = textH + padY * 2;
    SelectObject(hdc, old);
}

void CandPaint(HWND hwnd) {
    PAINTSTRUCT ps;
    HDC hdc = BeginPaint(hwnd, &ps);
    RECT rc;
    GetClientRect(hwnd, &rc);

    HDC mem = CreateCompatibleDC(hdc);
    HBITMAP bmp = CreateCompatibleBitmap(hdc, rc.right, rc.bottom);
    HGDIOBJ oldBmp = SelectObject(mem, bmp);

    HBRUSH bg = CreateSolidBrush(RGB(252, 252, 252));
    FillRect(mem, &rc, bg);
    DeleteObject(bg);

    // 标签与矩形不一致时（例如首帧前 rects 被清空）现场补算，避免画出空白框
    if (g_cand.rects.size() != g_cand.labels.size()) {
        CandLayout(mem);
    }

    HFONT font = g_cand.font ? g_cand.font : (HFONT)GetStockObject(DEFAULT_GUI_FONT);
    HGDIOBJ oldFont = SelectObject(mem, font);
    TEXTMETRICW tm = {0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0};
    GetTextMetricsW(mem, &tm);
    SetBkMode(mem, TRANSPARENT);
    SetTextAlign(mem, TA_LEFT | TA_BASELINE);

    int drawn = 0;
    for (size_t i = 0; i < g_cand.rects.size() && i < g_cand.labels.size(); ++i) {
        const RECT& r = g_cand.rects[i];
        const bool selected = ((int)i == g_cand.sel);
        RECT box = r;
        InflateRect(&box, MulDiv(4, g_cand.dpi, 96), MulDiv(2, g_cand.dpi, 96));
        if (selected) {
            HBRUSH selBrush = CreateSolidBrush(RGB(0, 103, 192));
            FillRect(mem, &box, selBrush);
            DeleteObject(selBrush);
        }
        SetTextColor(mem, selected ? RGB(255, 255, 255) : RGB(30, 30, 30));
        const int boxH = box.bottom - box.top;
        const int textH = tm.tmAscent + tm.tmDescent;
        const int baseline = box.top + (boxH - textH) / 2 + tm.tmAscent;
        if (TextOutW(mem, r.left, baseline, g_cand.labels[i].c_str(),
                     (int)g_cand.labels[i].size())) {
            ++drawn;
        }
    }

    HPEN pen = CreatePen(PS_SOLID, 1, RGB(190, 190, 190));
    HGDIOBJ oldPen = SelectObject(mem, pen);
    HGDIOBJ oldBrush = SelectObject(mem, GetStockObject(NULL_BRUSH));
    Rectangle(mem, 0, 0, rc.right, rc.bottom);
    SelectObject(mem, oldPen);
    SelectObject(mem, oldBrush);
    DeleteObject(pen);

    BitBlt(hdc, 0, 0, rc.right, rc.bottom, mem, 0, 0, SRCCOPY);
    SelectObject(mem, oldFont);
    SelectObject(mem, oldBmp);
    DeleteObject(bmp);
    DeleteDC(mem);
    EndPaint(hwnd, &ps);

    ImmLog("paint rc=%ldx%ld items=%u labels=%u drawn=%d tm=%ld/%ld font=%d sel=%d",
           (long)rc.right, (long)rc.bottom, (unsigned)g_cand.rects.size(),
           (unsigned)g_cand.labels.size(), drawn, (long)tm.tmHeight, (long)tm.tmAscent,
           g_cand.font ? 1 : 0, g_cand.sel);
}

POINT ComputeAnchor(HIMC hIMC) {
    POINT pt = {0, 0};
    GUITHREADINFO gti = {};
    gti.cbSize = sizeof(gti);
    if (GetGUIThreadInfo(GetCurrentThreadId(), &gti) && gti.hwndCaret) {
        POINT p = {gti.rcCaret.left, gti.rcCaret.bottom};
        if (ClientToScreen(gti.hwndCaret, &p)) return p;
    }
    PINPUTCONTEXT pIMC = LoadImmApi() ? g_imm.LockIMC(hIMC) : nullptr;
    if (pIMC) {
        POINT p = pIMC->cfCompForm.ptCurrentPos;
        HWND hwndApp = pIMC->hWnd;
        g_imm.UnlockIMC(hIMC);
        if ((p.x > 0 || p.y > 0) && hwndApp && ClientToScreen(hwndApp, &p)) return p;
    }
    if (GetCaretPos(&pt)) {
        HWND focus = GetFocus();
        if (focus && ClientToScreen(focus, &pt)) return pt;
    }
    return pt;
}

void CandReposition() {
    if (!g_cand.hwnd || !g_cand.hIMC) return;
    POINT pt = ComputeAnchor(g_cand.hIMC);
    int x = pt.x;
    int y = pt.y - g_cand.h - MulDiv(4, g_cand.dpi, 96);
    MONITORINFO mi = {sizeof(mi)};
    HMONITOR mon = MonitorFromPoint(pt, MONITOR_DEFAULTTONEAREST);
    if (GetMonitorInfoW(mon, &mi)) {
        if (y < mi.rcWork.top) y = pt.y + MulDiv(22, g_cand.dpi, 96);
        if (x + g_cand.w > mi.rcWork.right) x = mi.rcWork.right - g_cand.w;
        if (x < mi.rcWork.left) x = mi.rcWork.left;
        if (y + g_cand.h > mi.rcWork.bottom) y = mi.rcWork.bottom - g_cand.h;
    }
    SetWindowPos(g_cand.hwnd, HWND_TOPMOST, x, y, g_cand.w, g_cand.h,
                 SWP_NOACTIVATE | SWP_SHOWWINDOW);
    g_cand.visible = true;
    // 同步重绘：不依赖宿主程序的消息循环是否及时处理 WM_PAINT，
    // 否则窗口可能已经显示但还没画过，看起来是空白框。
    InvalidateRect(g_cand.hwnd, nullptr, TRUE);
    UpdateWindow(g_cand.hwnd);
    ImmLog("reposition %d,%d %dx%d labels=%u dpi=%d", x, y, g_cand.w, g_cand.h,
           (unsigned)g_cand.labels.size(), g_cand.dpi);
}

LRESULT CALLBACK CandProc(HWND hwnd, UINT msg, WPARAM wp, LPARAM lp) {
    switch (msg) {
        case WM_PAINT:
            CandPaint(hwnd);
            return 0;
        case WM_ERASEBKGND:
            return 1;
        case WM_IMM_REPOSITION:
            if (!g_cand.labels.empty()) CandReposition();
            return 0;
        case WM_LBUTTONUP: {
            POINT p = {GET_X_LPARAM(lp), GET_Y_LPARAM(lp)};
            for (size_t i = 0; i < g_cand.rects.size(); ++i) {
                RECT r = g_cand.rects[i];
                InflateRect(&r, MulDiv(3, g_cand.dpi, 96), MulDiv(1, g_cand.dpi, 96));
                if (PtInRect(&r, p)) {
                    HIMC hIMC = g_cand.hIMC;
                    int index = g_cand.sel / kPageSize * kPageSize + (int)i;
                    CommitCandidate(hIMC, index);
                    return 0;
                }
            }
            return 0;
        }
        default:
            return DefWindowProcW(hwnd, msg, wp, lp);
    }
}

void CandEnsureWindow() {
    if (g_cand.hwnd) return;
    WNDCLASSEXW wc = {};
    wc.cbSize = sizeof(wc);
    wc.style = CS_DROPSHADOW;
    wc.lpfnWndProc = CandProc;
    wc.hInstance = g_hInst;
    wc.hCursor = LoadCursorW(nullptr, IDC_ARROW);
    wc.lpszClassName = kCandClass;
    RegisterClassExW(&wc);
    g_cand.hwnd = CreateWindowExW(WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE | WS_EX_TOPMOST, kCandClass,
                                  L"", WS_POPUP, 0, 0, 0, 0, nullptr, nullptr, g_hInst, nullptr);
    CandApplyFont();
}

void CandShow(HIMC hIMC, const std::vector<Candidate>& items, int sel) {
    CandEnsureWindow();
    if (!g_cand.hwnd) return;
    g_cand.hIMC = hIMC;
    g_cand.sel = sel;
    g_cand.labels.clear();
    const int pageStart = sel / kPageSize * kPageSize;
    for (int i = pageStart; i < (int)items.size() && i < pageStart + kPageSize; ++i) {
        wchar_t buf[64];
        int local = i - pageStart + 1;
        swprintf_s(buf, L"%d.%s", local, items[i].text.c_str());
        g_cand.labels.push_back(buf);
    }
    if (g_cand.labels.empty()) {
        CandHide();
        return;
    }
    {
        HDC hdc = GetDC(g_cand.hwnd);
        CandLayout(hdc);
        ReleaseDC(g_cand.hwnd, hdc);
    }
    InvalidateRect(g_cand.hwnd, nullptr, FALSE);
    // 等应用处理完组字消息、更新光标位置后再定位显示
    PostMessageW(g_cand.hwnd, WM_IMM_REPOSITION, 0, 0);
}

void CandHide() {
    g_cand.labels.clear();
    g_cand.rects.clear();
    g_cand.hIMC = nullptr;
    if (g_cand.hwnd && g_cand.visible) {
        ShowWindow(g_cand.hwnd, SW_HIDE);
    }
    g_cand.visible = false;
}

// ---------------------------------------------------------------- 消息生成
struct MsgOut {
    LPTRANSMSGLIST list;
    UINT cap;
    explicit MsgOut(LPTRANSMSGLIST l) : list(l) {
        cap = 4;  // imm32 的 TRANSMSGLIST 固定 4 条上限
        if (list) list->uMsgCount = 0;
    }
    void Add(UINT msg, WPARAM wp, LPARAM lp) {
        if (!list || list->uMsgCount >= cap) return;
        UINT i = list->uMsgCount++;
        list->TransMsg[i].message = msg;
        list->TransMsg[i].wParam = wp;
        list->TransMsg[i].lParam = lp;
    }
};

void StartCompositionMsg(MsgOut& out, HIMC hIMC, bool& composing) {
    if (!composing) {
        composing = true;
        out.Add(WM_IME_STARTCOMPOSITION, 0, 0);
    }
}

void EmitComposition(MsgOut& out, HIMC hIMC, const std::wstring& comp, bool& composing,
                     std::vector<Candidate>& cands, int sel) {
    if (!SetIMCStrings(hIMC, comp, L"")) {
        ImmLog("SetIMCStrings(comp) failed");
    }
    StartCompositionMsg(out, hIMC, composing);
    out.Add(WM_IME_COMPOSITION, (WPARAM)hIMC, GCS_COMPSTR | GCS_COMPATTR | GCS_CURSORPOS);
    if (!cands.empty()) {
        CandShow(hIMC, cands, sel);
    }
}

void EmitResult(MsgOut& out, HIMC hIMC, const std::wstring& text, bool& composing) {
    if (!SetIMCStrings(hIMC, L"", text)) {
        // 兜底：逐字符 WM_CHAR
        HWND hwnd = IMCWindow(hIMC);
        for (wchar_t ch : text) {
            if (hwnd) PostMessageW(hwnd, WM_CHAR, (WPARAM)ch, 1);
        }
        ImmLog("EmitResult: IMC write failed, fallback WM_CHAR");
    } else {
        wchar_t buf[128] = {0};
        LONG n = g_imm.GetCompositionString(hIMC, GCS_RESULTSTR, buf, sizeof(buf) - sizeof(wchar_t));
        if (n <= 0) ImmLog("EmitResult: 应用读不到结果串 (len=%ld)", (long)n);
        out.Add(WM_IME_COMPOSITION, (WPARAM)hIMC, GCS_RESULTSTR);
    }
    if (composing) {
        composing = false;
        out.Add(WM_IME_ENDCOMPOSITION, 0, 0);
    }
    CandHide();
}

void EmitCancel(MsgOut& out, HIMC hIMC, bool& composing) {
    SetIMCStrings(hIMC, L"", L"");
    if (composing) {
        out.Add(WM_IME_COMPOSITION, (WPARAM)hIMC, GCS_COMPSTR);
        out.Add(WM_IME_ENDCOMPOSITION, 0, 0);
        composing = false;
    }
    CandHide();
}

// ---------------------------------------------------------------- 输入逻辑
bool KeyDown(const BYTE* ks, int vk) {
    if (!ks || vk < 0 || vk > 255) return false;
    return (ks[vk] & 0x80) != 0;
}

bool HasCommandModifier(const BYTE* ks) {
    return KeyDown(ks, VK_CONTROL) || KeyDown(ks, VK_MENU) || KeyDown(ks, VK_LWIN) ||
           KeyDown(ks, VK_RWIN);
}

bool IsLetter(UINT vk) { return vk >= 'A' && vk <= 'Z'; }

wchar_t PunctuationFor(UINT vk) {
    switch (vk) {
        case VK_OEM_COMMA: return L'，';
        case VK_OEM_PERIOD: return L'。';
        case VK_OEM_1: return L'；';
        case VK_OEM_2: return L'？';
        case VK_OEM_3: return L'·';
        case VK_OEM_4: return L'【';
        case VK_OEM_5: return L'、';
        case VK_OEM_6: return L'】';
        case VK_OEM_7: return L'’';
        default: return 0;
    }
}

bool ImeOpen(HIMC hIMC) {
    if (!LoadImmApi()) return false;
    return g_imm.GetOpenStatus(hIMC) ? true : false;
}

void RefreshCandidates(ImeState& st) {
    st.cands.clear();
    if (st.input.empty()) return;
    st.cands = g_dict.Query(st.input, 50);
    if (st.sel >= (int)st.cands.size()) st.sel = 0;
}

void MoveSelection(ImeState& st, int delta) {
    if (st.cands.empty()) return;
    const int count = (int)st.cands.size();
    const int page = st.sel / kPageSize;
    int next = st.sel + delta;
    const int lo = page * kPageSize;
    const int hi = std::min(count, (page + 1) * kPageSize);
    if (next < lo) next = lo;
    if (next >= hi) next = hi - 1;
    st.sel = std::max(0, std::min(count - 1, next));
}

void ChangePage(ImeState& st, int step) {
    if (st.cands.empty()) return;
    const int count = (int)st.cands.size();
    const int pageCount = (count + kPageSize - 1) / kPageSize;
    int page = st.sel / kPageSize + step;
    if (page < 0) page = pageCount - 1;
    if (page >= pageCount) page = 0;
    st.sel = page * kPageSize;
}

void ResetState(ImeState& st) {
    st.input.clear();
    st.cands.clear();
    st.sel = 0;
    st.composing = false;
}

// 供候选窗鼠标点击调用
void CommitCandidate(HIMC hIMC, int index) {
    if (!hIMC) return;
    ImeState& st = State(hIMC);
    if (index < 0 || index >= (int)st.cands.size()) return;
    std::wstring text = st.cands[index].text;
    std::string key = st.input;
    bool composing = st.composing;
    MsgOut out(nullptr);
    // 没有 TRANSMSGLIST 时直接发给应用窗口
    HWND hwndApp = IMCWindow(hIMC);
    SetIMCStrings(hIMC, L"", text);
    g_dict.Learn(text, key);
    ResetState(st);
    CandHide();
    if (hwndApp) {
        SendMessageW(hwndApp, WM_IME_COMPOSITION, (WPARAM)hIMC, GCS_RESULTSTR);
        if (composing) SendMessageW(hwndApp, WM_IME_ENDCOMPOSITION, 0, 0);
    }
    ImmLog("mouse commit index=%d", index);
}

}  // namespace

// ================================================================ 导出入口
extern "C" {

BOOL WINAPI ImeInquire(LPIMEINFO pInfo, LPWSTR uiClass, DWORD sysInfoFlags) {
    (void)sysInfoFlags;
    if (!pInfo || !uiClass) return FALSE;
    RegisterUiClass();
    pInfo->dwPrivateDataSize = 0;
    pInfo->fdwProperty = IME_PROP_UNICODE | IME_PROP_AT_CARET;
    pInfo->fdwConversionCaps = IME_CMODE_NATIVE | IME_CMODE_ALPHANUMERIC;
    pInfo->fdwSentenceCaps = 0;
    pInfo->fdwUICaps = 0;
    pInfo->fdwSCSCaps = SCS_CAP_COMPSTR;
    pInfo->fdwSelectCaps = 0;
    wcsncpy_s(uiClass, IME_UI_CLASS_NAME_SIZE, kUiClass, _TRUNCATE);
    ImmLog("ImeInquire pid=%lu class=%ls", (unsigned long)GetCurrentProcessId(), uiClass);
    return TRUE;
}

BOOL WINAPI ImeConfigure(HKL hkl, HWND hwnd, DWORD mode, LPVOID data) {
    (void)hkl; (void)hwnd; (void)mode; (void)data;
    return TRUE;
}

DWORD WINAPI ImeConversionList(HIMC hIMC, LPCWSTR source, LPCANDIDATELIST dest, DWORD bufLen,
                               UINT flag) {
    (void)hIMC; (void)source; (void)dest; (void)bufLen; (void)flag;
    return 0;
}

BOOL WINAPI ImeDestroy(UINT reserved) {
    (void)reserved;
    return TRUE;
}

LRESULT WINAPI ImeEscape(HIMC hIMC, UINT subFunc, LPVOID data) {
    (void)hIMC; (void)subFunc; (void)data;
    return 0;
}

BOOL WINAPI ImeProcessKey(HIMC hIMC, UINT vk, LPARAM lParam, CONST LPBYTE keyState) {
    (void)lParam;
    if (IsLetter(vk) || vk == VK_SPACE || vk == VK_RETURN) {
        ImmLog("processkey vk=%u imc=%p", vk, (void*)hIMC);
    }
    if (!hIMC || !keyState) return FALSE;
    if (vk == VK_SHIFT) {
        return TRUE;  // 只用于中英切换，不让应用看到
    }
    if (vk == VK_PACKET) return FALSE;
    if (HasCommandModifier(keyState)) return FALSE;

    ImeState& st = State(hIMC);
    if (st.composing) {
        if (IsLetter(vk)) return TRUE;
        switch (vk) {
            case VK_SPACE:
            case VK_RETURN:
            case VK_ESCAPE:
            case VK_BACK:
            case VK_LEFT:
            case VK_RIGHT:
            case VK_UP:
            case VK_DOWN:
            case VK_PRIOR:
            case VK_NEXT:
            case VK_OEM_MINUS:
            case VK_OEM_PLUS:
            case VK_OEM_COMMA:
            case VK_OEM_PERIOD:
            case VK_OEM_4:
            case VK_OEM_6:
                return TRUE;
            default:
                return vk >= '1' && vk <= '9';
        }
    }
    if (!ImeOpen(hIMC)) return FALSE;
    if (IsLetter(vk)) return TRUE;
    if (PunctuationFor(vk) != 0 && !KeyDown(keyState, VK_SHIFT)) return TRUE;
    return FALSE;
}

BOOL WINAPI ImeSelect(HIMC hIMC, BOOL select) {
    ImmLog("ImeSelect hIMC=%p select=%d", (void*)hIMC, select ? 1 : 0);
    if (hIMC) {
        ImeState& st = State(hIMC);
        if (!select) {
            ResetState(st);
        }
    }
    if (!select) CandHide();
    return TRUE;
}

BOOL WINAPI ImeSetActiveContext(HIMC hIMC, BOOL flag) {
    (void)hIMC; (void)flag;
    return TRUE;
}

UINT WINAPI ImeToAsciiEx(UINT vk, UINT scanCode, CONST LPBYTE keyState, LPTRANSMSGLIST transBuf,
                         UINT fuState, HIMC hIMC) {
    (void)scanCode; (void)fuState;
    if (!transBuf) return 0;
    MsgOut out(transBuf);
    if (!hIMC || !keyState) return 0;
    if (!LoadImmApi()) return 0;

    EnsureDict();
    ImeState& st = State(hIMC);

    if (vk == VK_SHIFT) {
        const bool down = KeyDown(keyState, VK_SHIFT);
        if (down) {
            st.shiftDown = true;
        } else {
            if (st.shiftDown && !st.composing) {
                const BOOL open = g_imm.GetOpenStatus(hIMC);
                g_imm.SetOpenStatus(hIMC, open ? FALSE : TRUE);
                ImmLog("shift toggle open=%d", open ? 0 : 1);
            }
            st.shiftDown = false;
        }
        return 0;
    }

    if (HasCommandModifier(keyState)) return 0;

    if (st.composing) {
        if (IsLetter(vk)) {
            if (st.input.size() < kMaxInput) {
                st.input.push_back((char)('a' + (vk - 'A')));
                st.sel = 0;
                RefreshCandidates(st);
                EmitComposition(out, hIMC, std::wstring(st.input.begin(), st.input.end()),
                                st.composing, st.cands, st.sel);
            }
            return out.list->uMsgCount;
        }
        switch (vk) {
            case VK_SPACE: {
                std::wstring text;
                if (!st.cands.empty() && st.sel < (int)st.cands.size()) {
                    text = st.cands[st.sel].text;
                    g_dict.Learn(text, st.input);
                } else {
                    text.assign(st.input.begin(), st.input.end());
                }
                EmitResult(out, hIMC, text, st.composing);
                ResetState(st);
                return out.list->uMsgCount;
            }
            case VK_RETURN: {
                std::wstring text(st.input.begin(), st.input.end());
                EmitResult(out, hIMC, text, st.composing);
                ResetState(st);
                return out.list->uMsgCount;
            }
            case VK_ESCAPE:
                EmitCancel(out, hIMC, st.composing);
                ResetState(st);
                return out.list->uMsgCount;
            case VK_BACK:
                if (!st.input.empty()) st.input.pop_back();
                if (st.input.empty()) {
                    EmitCancel(out, hIMC, st.composing);
                    ResetState(st);
                } else {
                    st.sel = 0;
                    RefreshCandidates(st);
                    EmitComposition(out, hIMC, std::wstring(st.input.begin(), st.input.end()),
                                    st.composing, st.cands, st.sel);
                }
                return out.list->uMsgCount;
            case VK_LEFT:
                MoveSelection(st, -1);
                EmitComposition(out, hIMC, std::wstring(st.input.begin(), st.input.end()),
                                st.composing, st.cands, st.sel);
                return out.list->uMsgCount;
            case VK_RIGHT:
                MoveSelection(st, 1);
                EmitComposition(out, hIMC, std::wstring(st.input.begin(), st.input.end()),
                                st.composing, st.cands, st.sel);
                return out.list->uMsgCount;
            case VK_UP:
            case VK_PRIOR:
            case VK_OEM_MINUS:
            case VK_OEM_4:
                ChangePage(st, -1);
                EmitComposition(out, hIMC, std::wstring(st.input.begin(), st.input.end()),
                                st.composing, st.cands, st.sel);
                return out.list->uMsgCount;
            case VK_DOWN:
            case VK_NEXT:
            case VK_OEM_PLUS:
            case VK_OEM_6:
            case VK_OEM_COMMA:
            case VK_OEM_PERIOD:
                ChangePage(st, 1);
                EmitComposition(out, hIMC, std::wstring(st.input.begin(), st.input.end()),
                                st.composing, st.cands, st.sel);
                return out.list->uMsgCount;
            default:
                break;
        }
        if (vk >= '1' && vk <= '9') {
            const int index = st.sel / kPageSize * kPageSize + (int)(vk - '1');
            if (index >= 0 && index < (int)st.cands.size()) {
                std::wstring text = st.cands[index].text;
                g_dict.Learn(text, st.input);
                EmitResult(out, hIMC, text, st.composing);
                ResetState(st);
            }
            return out.list->uMsgCount;
        }
        // 其他键：先把当前候选上屏，再说
        return out.list->uMsgCount;
    }

    if (!ImeOpen(hIMC)) return 0;

    if (IsLetter(vk)) {
        st.input.clear();
        st.input.push_back((char)('a' + (vk - 'A')));
        st.sel = 0;
        RefreshCandidates(st);
        EmitComposition(out, hIMC, std::wstring(st.input.begin(), st.input.end()), st.composing,
                        st.cands, st.sel);
        return out.list->uMsgCount;
    }

    if (!KeyDown(keyState, VK_SHIFT)) {
        const wchar_t punct = PunctuationFor(vk);
        if (punct) {
            SetIMCStrings(hIMC, L"", std::wstring(1, punct));
            out.Add(WM_IME_COMPOSITION, (WPARAM)hIMC, GCS_RESULTSTR);
            return out.list->uMsgCount;
        }
    }
    return 0;
}

BOOL WINAPI NotifyIME(HIMC hIMC, DWORD action, DWORD index, DWORD value) {
    (void)value;
    switch (action) {
        case NI_COMPOSITIONSTR:
            if (index == CPS_CANCEL && hIMC) {
                ImeState& st = State(hIMC);
                if (st.composing) {
                    HWND hwndApp = IMCWindow(hIMC);
                    SetIMCStrings(hIMC, L"", L"");
                    ResetState(st);
                    CandHide();
                    if (hwndApp) {
                        SendMessageW(hwndApp, WM_IME_COMPOSITION, (WPARAM)hIMC, GCS_COMPSTR);
                        SendMessageW(hwndApp, WM_IME_ENDCOMPOSITION, 0, 0);
                    }
                }
            }
            return TRUE;
        default:
            return TRUE;
    }
}

BOOL WINAPI ImeSetCompositionString(HIMC hIMC, DWORD index, LPVOID comp, DWORD compLen,
                                    LPVOID read, DWORD readLen) {
    (void)hIMC; (void)index; (void)comp; (void)compLen; (void)read; (void)readLen;
    return FALSE;
}

BOOL WINAPI ImeRegisterWord(LPCWSTR reading, DWORD style, LPCWSTR str) {
    (void)reading; (void)style; (void)str;
    return FALSE;
}

BOOL WINAPI ImeUnregisterWord(LPCWSTR reading, DWORD style, LPCWSTR str) {
    (void)reading; (void)style; (void)str;
    return FALSE;
}

UINT WINAPI ImeGetRegisterWordStyle(UINT item, LPSTYLEBUFW styleBuf) {
    (void)item; (void)styleBuf;
    return 0;
}

UINT WINAPI ImeEnumRegisterWord(REGISTERWORDENUMPROCW proc, LPCWSTR reading, DWORD style,
                                LPCWSTR str, LPVOID data) {
    (void)proc; (void)reading; (void)style; (void)str; (void)data;
    return 0;
}

}  // extern "C"

// ================================================================ 输入法 UI 窗口
// 系统会为本 IME 创建一个该类窗口；在这里屏蔽系统默认的组字/候选窗口绘制
// （组字由应用内联显示，候选由我们自己画）。
namespace {

LRESULT CALLBACK UiWndProc(HWND hwnd, UINT msg, WPARAM wp, LPARAM lp) {
    switch (msg) {
        case WM_IME_SETCONTEXT:
            lp &= ~(ISC_SHOWUICOMPOSITIONWINDOW | ISC_SHOWUIGUIDELINE |
                    ISC_SHOWUICANDIDATEWINDOW | ISC_SHOWUIALLCANDIDATEWINDOW);
            return DefWindowProcW(hwnd, msg, wp, lp);
        default:
            return DefWindowProcW(hwnd, msg, wp, lp);
    }
}

bool RegisterUiClass() {
    WNDCLASSEXW wc = {};
    wc.cbSize = sizeof(wc);
    wc.lpfnWndProc = UiWndProc;
    wc.hInstance = g_hInst;
    wc.lpszClassName = kUiClass;
    if (RegisterClassExW(&wc)) return true;
    return GetLastError() == ERROR_CLASS_ALREADY_EXISTS;
}

}  // namespace

BOOL WINAPI DllMain(HINSTANCE inst, DWORD reason, LPVOID reserved) {
    (void)reserved;
    if (reason == DLL_PROCESS_ATTACH) {
        // DllMain 里只做最少的事（避免在加载器锁里做任何可能失败的操作）
        g_hInst = inst;
        DisableThreadLibraryCalls(inst);
        ImmLog("DllMain attach pid=%lu", (unsigned long)GetCurrentProcessId());
    }
    return TRUE;
}
