// 极简拼音 · 独立桌面输入条
// 全局热键唤出悬浮输入条，输入拼音选词后，把中文发送到唤出前的窗口。
#include <windows.h>
#include <windowsx.h>
#include <imm.h>

#include <string>
#include <vector>
#include <cstdarg>
#include <cstdio>
#include <cstring>
#include <cstdint>

#include "Dictionary.h"

#pragma comment(lib, "imm32.lib")

namespace {

const wchar_t kPanelClass[] = L"JiJianPinyinPanel";
const wchar_t kTargetClass[] = L"JiJianPinyinSelfTarget";
const int kHotkeyId = 0x4A50;  // JP
const UINT WM_TRAY = WM_APP + 1;
const UINT WM_ACTIVATE_PANEL = WM_APP + 2;
const UINT_PTR kTimerShowOnce = 1;
const int kPageSize = 9;

std::wstring ExeDir() {
    wchar_t path[MAX_PATH] = {0};
    GetModuleFileNameW(nullptr, path, MAX_PATH);
    std::wstring p(path);
    size_t pos = p.find_last_of(L"\\/");
    return pos == std::wstring::npos ? p : p.substr(0, pos);
}

std::wstring Utf8ToWide(const std::string& s) {
    if (s.empty()) return std::wstring();
    int n = MultiByteToWideChar(CP_UTF8, 0, s.c_str(), (int)s.size(), nullptr, 0);
    std::wstring w((size_t)n, L'\0');
    MultiByteToWideChar(CP_UTF8, 0, s.c_str(), (int)s.size(), &w[0], n);
    return w;
}

struct App {
    HWND hwnd = nullptr;
    HWND target = nullptr;
    HWND selftestEdit = nullptr;
    bool selftest = false;
    bool visible = false;
    bool trayAdded = false;
    std::string input;
    std::vector<Candidate> cands;
    int sel = 0;
    int dpi = 96;
    Dictionary dict;
    HFONT fontInput = nullptr;
    HFONT fontCand = nullptr;
    HFONT fontHint = nullptr;
    RECT itemRects[kPageSize] = {};
    int pageStart = 0;
    int pageCount = 1;
    wchar_t hotkeyName[64] = L"Ctrl+Alt+Space";
    NOTIFYICONDATAW nid = {};
};

App g_app;

void Log(const wchar_t* fmt, ...) {
    wchar_t dir[MAX_PATH] = {0};
    if (GetTempPathW(MAX_PATH, dir) == 0) return;
    std::wstring path(dir);
    path += L"jijian_desktop.log";
    FILE* file = nullptr;
    if (_wfopen_s(&file, path.c_str(), L"ab") != 0 || !file) return;
    wchar_t buf[1024] = {0};
    va_list ap;
    va_start(ap, fmt);
    _vsnwprintf_s(buf, _TRUNCATE, fmt, ap);
    va_end(ap);
    int need = WideCharToMultiByte(CP_UTF8, 0, buf, -1, nullptr, 0, nullptr, nullptr);
    if (need > 1) {
        std::string u((size_t)need - 1, '\0');
        WideCharToMultiByte(CP_UTF8, 0, buf, -1, &u[0], need, nullptr, nullptr);
        fprintf(file, "[pid=%lu] ", GetCurrentProcessId());
        fwrite(u.data(), 1, u.size(), file);
        fputc('\n', file);
    }
    fclose(file);
}

int Scale(int value) {
    return MulDiv(value, g_app.dpi, 96);
}

bool IsDesktopWindow(HWND hwnd);
void CopyToClipboard(HWND owner, const std::wstring& text);
void Balloon(App& app, const wchar_t* title, const wchar_t* text);

void RefreshCandidates(App& app) {
    app.cands = app.dict.Query(app.input, 50);
    app.sel = 0;
    app.pageStart = 0;
    app.pageCount = app.cands.empty() ? 1 : ((int)app.cands.size() + kPageSize - 1) / kPageSize;
}

void HidePanel(App& app) {
    if (app.hwnd) ShowWindow(app.hwnd, SW_HIDE);
    app.visible = false;
}

UINT SendUnicodeText(const std::wstring& text) {
    if (text.empty()) return 0;
    std::vector<INPUT> inputs;
    inputs.reserve(text.size() * 2);
    for (wchar_t ch : text) {
        INPUT down = {};
        down.type = INPUT_KEYBOARD;
        down.ki.wScan = ch;
        down.ki.dwFlags = KEYEVENTF_UNICODE;
        inputs.push_back(down);
        INPUT up = down;
        up.ki.dwFlags = KEYEVENTF_UNICODE | KEYEVENTF_KEYUP;
        inputs.push_back(up);
    }
    return SendInput((UINT)inputs.size(), inputs.data(), sizeof(INPUT));
}

void ForceForeground(HWND hwnd) {
    if (!hwnd || !IsWindow(hwnd)) return;
    HWND fg = GetForegroundWindow();
    if (fg == hwnd) return;
    DWORD myThread = GetCurrentThreadId();
    DWORD targetThread = GetWindowThreadProcessId(hwnd, nullptr);
    DWORD fgThread = fg ? GetWindowThreadProcessId(fg, nullptr) : 0;

    bool attachFg = fgThread && fgThread != myThread;
    bool attachTarget = targetThread && targetThread != myThread && targetThread != fgThread;
    if (attachFg) AttachThreadInput(fgThread, myThread, TRUE);
    if (attachTarget) AttachThreadInput(targetThread, myThread, TRUE);
    SetForegroundWindow(hwnd);
    if (attachTarget) AttachThreadInput(targetThread, myThread, FALSE);
    if (attachFg) AttachThreadInput(fgThread, myThread, FALSE);
    Log(L"ForceForeground hwnd=%p from=%p now=%p", (void*)hwnd, (void*)fg,
        (void*)GetForegroundWindow());
}


void Commit(App& app, int index) {
    std::wstring text;
    if (index >= 0 && index < (int)app.cands.size()) {
        text = app.cands[index].text;
    } else {
        text = Utf8ToWide(app.input);
    }
    if (text.empty()) {
        HidePanel(app);
        return;
    }
    if (!app.input.empty()) {
        app.dict.Learn(text, app.input);
        app.dict.SaveUser();
    }

    HWND target = app.target;
    std::string key = app.input;
    HidePanel(app);
    app.input.clear();
    app.cands.clear();
    app.sel = 0;

    if (app.selftest) {
        for (wchar_t ch : text) {
            SendMessageW(app.selftestEdit, WM_CHAR, (WPARAM)ch, 1);
        }
        return;
    }
    if (!target || !IsWindow(target)) {
        Log(L"commit: no target, copy to clipboard key=[%hs]", key.c_str());
        CopyToClipboard(app.hwnd, text);
        Balloon(app, L"没有可输入的目标窗口", L"内容已复制到剪贴板，请先点进输入框再唤出。");
        return;
    }
    Log(L"target=%p key=[%hs]", (void*)target, key.c_str());
    ForceForeground(target);
    for (int i = 0; i < 4 && GetForegroundWindow() != target; ++i) {
        Sleep(30);
        ForceForeground(target);
    }
    Sleep(50);
    HWND fg = GetForegroundWindow();
    DWORD fgThread = GetWindowThreadProcessId(fg, nullptr);
    GUITHREADINFO gi = {};
    gi.cbSize = sizeof(gi);
    GetGUIThreadInfo(fgThread, &gi);
    UINT sent = SendUnicodeText(text);
    Log(L"commit key=[%hs] sent=%u err=%lu fg=%p target=%p focus=%p", key.c_str(), sent,
        GetLastError(), (void*)fg, (void*)target, (void*)gi.hwndFocus);
}

void UpdateFonts(App& app) {
    if (app.fontInput) DeleteObject(app.fontInput);
    if (app.fontCand) DeleteObject(app.fontCand);
    if (app.fontHint) DeleteObject(app.fontHint);
    app.fontInput = CreateFontW(-Scale(24), 0, 0, 0, FW_SEMIBOLD, FALSE, FALSE, FALSE,
                                DEFAULT_CHARSET, OUT_DEFAULT_PRECIS, CLIP_DEFAULT_PRECIS,
                                CLEARTYPE_QUALITY, DEFAULT_PITCH | FF_DONTCARE,
                                L"Microsoft YaHei UI");
    app.fontCand = CreateFontW(-Scale(19), 0, 0, 0, FW_NORMAL, FALSE, FALSE, FALSE,
                               DEFAULT_CHARSET, OUT_DEFAULT_PRECIS, CLIP_DEFAULT_PRECIS,
                               CLEARTYPE_QUALITY, DEFAULT_PITCH | FF_DONTCARE,
                               L"Microsoft YaHei UI");
    app.fontHint = CreateFontW(-Scale(13), 0, 0, 0, FW_NORMAL, FALSE, FALSE, FALSE,
                               DEFAULT_CHARSET, OUT_DEFAULT_PRECIS, CLIP_DEFAULT_PRECIS,
                               CLEARTYPE_QUALITY, DEFAULT_PITCH | FF_DONTCARE,
                               L"Microsoft YaHei UI");
}

void ShowPanel(App& app) {
    HWND fg = GetForegroundWindow();
    if (fg && fg != app.hwnd && IsWindow(fg) && !IsDesktopWindow(fg)) {
        app.target = fg;
    } else {
        app.target = nullptr;
    }
    app.input.clear();
    app.cands.clear();
    app.sel = 0;
    app.pageStart = 0;

    POINT pt = {};
    GetCursorPos(&pt);
    int w = Scale(660);
    int h = Scale(108);
    int x = pt.x - w / 3;
    int y = pt.y + Scale(24);
    MONITORINFO mi = {};
    mi.cbSize = sizeof(mi);
    HMONITOR mon = MonitorFromPoint(pt, MONITOR_DEFAULTTONEAREST);
    if (GetMonitorInfoW(mon, &mi)) {
        if (x + w > mi.rcWork.right) x = mi.rcWork.right - w;
        if (x < mi.rcWork.left) x = mi.rcWork.left;
        if (y + h > mi.rcWork.bottom) y = pt.y - h - Scale(24);
        if (y < mi.rcWork.top) y = mi.rcWork.top;
    }

    SetWindowPos(app.hwnd, HWND_TOPMOST, x, y, w, h, SWP_SHOWWINDOW);
    ShowWindow(app.hwnd, SW_SHOW);
    SetForegroundWindow(app.hwnd);
    ForceForeground(app.hwnd);
    SetFocus(app.hwnd);
    app.visible = true;
    Log(L"panel shown target=%p fg=%p rect=%d,%d,%d,%d", (void*)app.target, (void*)fg, (int)x,
        (int)y, (int)w, (int)h);
    InvalidateRect(app.hwnd, nullptr, TRUE);
}

void TogglePanel(App& app) {
    if (app.visible) {
        HidePanel(app);
    } else {
        ShowPanel(app);
    }
}

void DrawPanel(App& app, HDC dc, const RECT& rc) {
    HBRUSH bg = CreateSolidBrush(RGB(252, 252, 253));
    FillRect(dc, &rc, bg);
    DeleteObject(bg);
    HPEN border = CreatePen(PS_SOLID, 1, RGB(214, 218, 224));
    HGDIOBJ oldPen = SelectObject(dc, border);
    HGDIOBJ oldBrush = SelectObject(dc, GetStockObject(HOLLOW_BRUSH));
    Rectangle(dc, 0, 0, rc.right, rc.bottom);
    SelectObject(dc, oldPen);
    SelectObject(dc, oldBrush);
    DeleteObject(border);

    SetBkMode(dc, TRANSPARENT);
    int pad = Scale(16);

    // 输入行
    RECT inputRect = {pad, Scale(8), rc.right - pad, Scale(44)};
    HGDIOBJ oldFont = SelectObject(dc, app.fontInput);
    if (app.input.empty()) {
        SetTextColor(dc, RGB(150, 150, 155));
        DrawTextW(dc, L"输入拼音，空格上屏", -1, &inputRect, DT_LEFT | DT_VCENTER | DT_SINGLELINE);
    } else {
        std::wstring input = Utf8ToWide(app.input);
        SetTextColor(dc, RGB(25, 28, 34));
        DrawTextW(dc, input.c_str(), (int)input.size(), &inputRect,
                  DT_LEFT | DT_VCENTER | DT_SINGLELINE);
    }

    // 候选行
    int y = Scale(50);
    int numWidth = Scale(18);
    int gap = Scale(20);
    int x = pad;
    app.pageStart = app.cands.empty() ? 0 : (app.sel / kPageSize) * kPageSize;
    app.pageCount = app.cands.empty() ? 1 : ((int)app.cands.size() + kPageSize - 1) / kPageSize;
    SelectObject(dc, app.fontCand);
    for (int i = app.pageStart; i < (int)app.cands.size() && i < app.pageStart + kPageSize; ++i) {
        int local = i - app.pageStart;
        const std::wstring& text = app.cands[(size_t)i].text;
        SIZE sz = {};
        GetTextExtentPoint32W(dc, text.c_str(), (int)text.size(), &sz);
        int itemW = numWidth + sz.cx;
        RECT item = {x, y, x + itemW, y + Scale(28)};
        app.itemRects[local] = item;
        bool selected = (i == app.sel);
        if (selected) {
            HBRUSH selBrush = CreateSolidBrush(RGB(45, 108, 223));
            HGDIOBJ ob = SelectObject(dc, selBrush);
            HGDIOBJ op = SelectObject(dc, GetStockObject(NULL_PEN));
            RoundRect(dc, item.left - Scale(6), item.top - Scale(2), item.right + Scale(6),
                      item.bottom + Scale(2), Scale(8), Scale(8));
            SelectObject(dc, ob);
            SelectObject(dc, op);
            DeleteObject(selBrush);
            SetTextColor(dc, RGB(255, 255, 255));
        } else {
            SetTextColor(dc, RGB(32, 34, 40));
        }
        wchar_t num[8];
        wsprintfW(num, L"%d", local + 1);
        RECT nr = item;
        nr.right = nr.left + numWidth;
        DrawTextW(dc, num, -1, &nr, DT_LEFT | DT_VCENTER | DT_SINGLELINE);
        RECT tr = item;
        tr.left = nr.right;
        DrawTextW(dc, text.c_str(), (int)text.size(), &tr,
                  DT_LEFT | DT_VCENTER | DT_SINGLELINE | DT_NOPREFIX);
        x += itemW + gap;
    }

    SelectObject(dc, app.fontHint);
    SetTextColor(dc, RGB(140, 142, 150));
    RECT hint = {pad, Scale(80), rc.right - pad, Scale(102)};
    wchar_t buf[128];
    if (!app.target) {
        wcscpy_s(buf, L"当前没有输入目标：上屏内容会复制到剪贴板 · Esc 关闭");
        DrawTextW(dc, buf, -1, &hint, DT_LEFT | DT_VCENTER | DT_SINGLELINE);
    } else if (app.cands.empty()) {
        DrawTextW(dc, app.input.empty() ? L"Esc 关闭" : L"无候选，Enter 直接上屏 · Esc 关闭", -1,
                  &hint, DT_LEFT | DT_VCENTER | DT_SINGLELINE);
    } else {
        wsprintfW(buf, L"← → 选择 · 数字选词 · 空格上屏 · Esc 关闭    %d/%d",
                  app.pageStart / kPageSize + 1, app.pageCount);
        DrawTextW(dc, buf, -1, &hint, DT_LEFT | DT_VCENTER | DT_SINGLELINE);
    }
    SelectObject(dc, oldFont);
}

void MoveSelection(App& app, int delta) {
    if (app.cands.empty()) return;
    int count = (int)app.cands.size();
    if (delta == 1 || delta == -1) {
        app.sel = (app.sel + delta + count) % count;
    } else {
        int page = app.sel / kPageSize + (delta > 0 ? 1 : -1);
        int pageCount = (count + kPageSize - 1) / kPageSize;
        if (page < 0) page = pageCount - 1;
        if (page >= pageCount) page = 0;
        app.sel = page * kPageSize;
    }
    InvalidateRect(app.hwnd, nullptr, FALSE);
}

bool IsDesktopWindow(HWND hwnd) {
    if (!hwnd) return true;
    wchar_t cls[64] = {0};
    GetClassNameW(hwnd, cls, 64);
    return wcscmp(cls, L"Progman") == 0 || wcscmp(cls, L"WorkerW") == 0 ||
           wcscmp(cls, L"Shell_TrayWnd") == 0;
}

void CopyToClipboard(HWND owner, const std::wstring& text) {
    if (!OpenClipboard(owner)) return;
    EmptyClipboard();
    size_t bytes = (text.size() + 1) * sizeof(wchar_t);
    HGLOBAL mem = GlobalAlloc(GMEM_MOVEABLE, bytes);
    if (mem) {
        void* dst = GlobalLock(mem);
        if (dst) {
            memcpy(dst, text.c_str(), bytes);
            GlobalUnlock(mem);
            SetClipboardData(CF_UNICODETEXT, mem);
        }
    }
    CloseClipboard();
}

void Balloon(App& app, const wchar_t* title, const wchar_t* text) {
    if (!app.trayAdded) return;
    app.nid.uFlags = NIF_INFO;
    wcscpy_s(app.nid.szInfoTitle, title);
    wcsncpy_s(app.nid.szInfo, text, _TRUNCATE);
    app.nid.dwInfoFlags = NIIF_INFO;
    Shell_NotifyIconW(NIM_MODIFY, &app.nid);
}


void AddTray(App& app) {
    app.nid.cbSize = sizeof(app.nid);
    app.nid.hWnd = app.hwnd;
    app.nid.uID = 1;
    app.nid.uFlags = NIF_ICON | NIF_MESSAGE | NIF_TIP;
    app.nid.uCallbackMessage = WM_TRAY;
    app.nid.hIcon = LoadIconW(nullptr, IDI_APPLICATION);
    wsprintfW(app.nid.szTip, L"极简拼音 · %s 唤出", app.hotkeyName);
    Shell_NotifyIconW(NIM_ADD, &app.nid);
    app.trayAdded = true;

    app.nid.uFlags = NIF_INFO;
    wcscpy_s(app.nid.szInfoTitle, L"极简拼音已启动");
    wsprintfW(app.nid.szInfo, L"按 %s 唤出输入条，双击托盘图标也可以。", app.hotkeyName);
    app.nid.dwInfoFlags = NIIF_INFO;
    Shell_NotifyIconW(NIM_MODIFY, &app.nid);
    Log(L"tray added");
}

void RemoveTray(App& app) {
    if (app.trayAdded) {
        Shell_NotifyIconW(NIM_DELETE, &app.nid);
        app.trayAdded = false;
    }
}

LRESULT CALLBACK PanelProc(HWND hwnd, UINT msg, WPARAM wp, LPARAM lp) {
    App& app = g_app;
    switch (msg) {
        case WM_CREATE:
            ImmAssociateContext(hwnd, nullptr);
            app.dpi = 96;
            if (HMODULE user32 = GetModuleHandleW(L"user32.dll")) {
                typedef UINT(WINAPI * FnDpi)(HWND);
                auto fn = reinterpret_cast<FnDpi>(GetProcAddress(user32, "GetDpiForWindow"));
                if (fn) {
                    UINT d = fn(hwnd);
                    if (d >= 72 && d <= 480) app.dpi = (int)d;
                }
            }
            UpdateFonts(app);
            return 0;
        case WM_HOTKEY:
            Log(L"WM_HOTKEY id=%u", (unsigned)wp);
            if (wp == kHotkeyId) TogglePanel(app);
            return 0;
        case WM_ACTIVATE_PANEL:
            Log(L"activate requested");
            ShowPanel(app);
            return 0;
        case WM_TIMER:
            if (wp == kTimerShowOnce) {
                KillTimer(hwnd, kTimerShowOnce);
                Log(L"first show");
                ShowPanel(app);
            }
            return 0;
        case WM_PAINT: {
            PAINTSTRUCT ps;
            HDC dc = BeginPaint(hwnd, &ps);
            RECT rc;
            GetClientRect(hwnd, &rc);
            HDC mem = CreateCompatibleDC(dc);
            HBITMAP bmp = CreateCompatibleBitmap(dc, rc.right, rc.bottom);
            HGDIOBJ oldBmp = SelectObject(mem, bmp);
            DrawPanel(app, mem, rc);
            BitBlt(dc, 0, 0, rc.right, rc.bottom, mem, 0, 0, SRCCOPY);
            SelectObject(mem, oldBmp);
            DeleteObject(bmp);
            DeleteDC(mem);
            EndPaint(hwnd, &ps);
            return 0;
        }
        case WM_CHAR: {
            wchar_t ch = (wchar_t)wp;
            if (ch >= L'a' && ch <= L'z') {
                if (app.input.size() < 48) {
                    app.input.push_back((char)ch);
                    RefreshCandidates(app);
                    InvalidateRect(hwnd, nullptr, FALSE);
                }
            } else if (ch >= L'A' && ch <= L'Z') {
                if (app.input.size() < 48) {
                    app.input.push_back((char)(ch - L'A' + L'a'));
                    RefreshCandidates(app);
                    InvalidateRect(hwnd, nullptr, FALSE);
                }
            } else if (ch >= L'1' && ch <= L'9') {
                int index = app.pageStart + (int)(ch - L'1');
                if (index >= 0 && index < (int)app.cands.size()) Commit(app, index);
            } else if (ch == L' ') {
                if (!app.cands.empty()) {
                    Commit(app, app.sel);
                } else if (!app.input.empty()) {
                    Commit(app, -1);
                }
            }
            return 0;
        }
        case WM_KEYDOWN: {
            if (wp == VK_ESCAPE) {
                HidePanel(app);
                return 0;
            }
            if (wp == VK_RETURN) {
                Commit(app, app.cands.empty() ? -1 : app.sel);
                return 0;
            }
            if (wp == VK_BACK) {
                if (!app.input.empty()) {
                    app.input.pop_back();
                    RefreshCandidates(app);
                    InvalidateRect(hwnd, nullptr, FALSE);
                } else {
                    HidePanel(app);
                }
                return 0;
            }
            if (wp == VK_LEFT) {
                MoveSelection(app, -1);
                return 0;
            }
            if (wp == VK_RIGHT) {
                MoveSelection(app, 1);
                return 0;
            }
            if (wp == VK_UP) {
                MoveSelection(app, -kPageSize);
                return 0;
            }
            if (wp == VK_DOWN || wp == VK_NEXT) {
                MoveSelection(app, kPageSize);
                return 0;
            }
            if (wp == VK_PRIOR) {
                MoveSelection(app, -kPageSize);
                return 0;
            }
            return 0;
        }
        case WM_LBUTTONUP: {
            POINT pt = {GET_X_LPARAM(lp), GET_Y_LPARAM(lp)};
            for (int i = 0; i < kPageSize; ++i) {
                const RECT& r = app.itemRects[i];
                if (PtInRect(&r, pt)) {
                    int index = app.pageStart + i;
                    if (index < (int)app.cands.size()) Commit(app, index);
                    break;
                }
            }
            return 0;
        }
        case WM_KILLFOCUS:
            if (!app.selftest) HidePanel(app);
            return 0;
        case WM_TRAY:
            if (LOWORD(lp) == WM_LBUTTONDBLCLK) {
                ShowPanel(app);
            } else if (LOWORD(lp) == WM_RBUTTONUP) {
                HMENU menu = CreatePopupMenu();
                AppendMenuW(menu, MF_STRING, 1, L"显示输入条");
                AppendMenuW(menu, MF_SEPARATOR, 0, nullptr);
                AppendMenuW(menu, MF_STRING, 2, L"退出");
                POINT pt;
                GetCursorPos(&pt);
                SetForegroundWindow(hwnd);
                int cmd = TrackPopupMenu(menu, TPM_RETURNCMD | TPM_RIGHTBUTTON, pt.x, pt.y, 0, hwnd,
                                        nullptr);
                DestroyMenu(menu);
                if (cmd == 1) ShowPanel(app);
                if (cmd == 2) DestroyWindow(hwnd);
            }
            return 0;
        case WM_DESTROY:
            UnregisterHotKey(hwnd, kHotkeyId);
            RemoveTray(app);
            PostQuitMessage(0);
            return 0;
        default:
            return DefWindowProcW(hwnd, msg, wp, lp);
    }
}

bool LoadDictionary(App& app) {
    std::wstring dir = ExeDir();
    if (app.dict.Load(dir + L"\\dict.bin")) return true;
    return app.dict.Load(dir + L"\\..\\dict\\dict.bin");
}

bool InitApp(App& app) {
    app.dpi = 96;
    if (!LoadDictionary(app)) return false;
    UpdateFonts(app);

    WNDCLASSEXW wc = {};
    wc.cbSize = sizeof(wc);
    wc.lpfnWndProc = PanelProc;
    wc.hInstance = GetModuleHandleW(nullptr);
    wc.hCursor = LoadCursorW(nullptr, IDC_ARROW);
    wc.lpszClassName = kPanelClass;
    RegisterClassExW(&wc);

    app.hwnd = CreateWindowExW(WS_EX_TOOLWINDOW | WS_EX_TOPMOST, kPanelClass, L"极简拼音",
                               WS_POPUP, 0, 0, Scale(660), Scale(108), nullptr, nullptr,
                               wc.hInstance, nullptr);
    if (!app.hwnd) {
        Log(L"CreateWindowEx failed err=%lu", GetLastError());
        return false;
    }
    Log(L"panel created hwnd=%p", (void*)app.hwnd);

    // 热键依次尝试，取第一个注册成功的
    struct HotkeySpec {
        UINT mod;
        UINT vk;
        const wchar_t* name;
    };
    const HotkeySpec specs[] = {
        {MOD_CONTROL | MOD_ALT, VK_SPACE, L"Ctrl+Alt+Space"},
        {MOD_CONTROL | MOD_SHIFT, VK_SPACE, L"Ctrl+Shift+Space"},
        {MOD_CONTROL | MOD_ALT, VK_OEM_3, L"Ctrl+Alt+`"},
    };
    BOOL hot = FALSE;
    for (const HotkeySpec& spec : specs) {
        if (RegisterHotKey(app.hwnd, kHotkeyId, spec.mod | MOD_NOREPEAT, spec.vk)) {
            hot = TRUE;
            wcscpy_s(app.hotkeyName, spec.name);
            break;
        }
        Log(L"RegisterHotKey failed for %s err=%lu", spec.name, GetLastError());
    }
    Log(L"hotkey=%s ok=%d", app.hotkeyName, hot ? 1 : 0);

    AddTray(app);
    if (!hot) {
        MessageBoxW(nullptr,
                    L"全局热键注册失败，可能已被其他程序占用。\n"
                    L"程序仍在运行，双击托盘图标可唤出输入条。",
                    L"极简拼音", MB_ICONWARNING);
    }
    return true;
}

// ---------------- selftest ----------------

FILE* g_testLog = nullptr;

std::string WideToUtf8(const std::wstring& s) {
    if (s.empty()) return std::string();
    int n = WideCharToMultiByte(CP_UTF8, 0, s.c_str(), (int)s.size(), nullptr, 0, nullptr, nullptr);
    std::string out((size_t)n, '\0');
    WideCharToMultiByte(CP_UTF8, 0, s.c_str(), (int)s.size(), &out[0], n, nullptr, nullptr);
    return out;
}

void TLog(const wchar_t* fmt, ...) {
    wchar_t buf[1024] = {0};
    va_list ap;
    va_start(ap, fmt);
    _vsnwprintf_s(buf, _TRUNCATE, fmt, ap);
    va_end(ap);
    std::string line = WideToUtf8(buf);
    if (g_testLog) {
        fwrite(line.data(), 1, line.size(), g_testLog);
        fputc('\n', g_testLog);
        fflush(g_testLog);
    }
    wprintf(L"%ls\n", buf);
}

LRESULT CALLBACK TargetProc(HWND hwnd, UINT msg, WPARAM wp, LPARAM lp) {
    return DefWindowProcW(hwnd, msg, wp, lp);
}

bool SavePanelBitmap(App& app, const std::wstring& path, int width, int height) {
    HDC screen = GetDC(nullptr);
    HDC mem = CreateCompatibleDC(screen);
    BITMAPINFO bi = {};
    bi.bmiHeader.biSize = sizeof(BITMAPINFOHEADER);
    bi.bmiHeader.biWidth = width;
    bi.bmiHeader.biHeight = height;
    bi.bmiHeader.biPlanes = 1;
    bi.bmiHeader.biBitCount = 32;
    bi.bmiHeader.biCompression = BI_RGB;
    void* bits = nullptr;
    HBITMAP bmp = CreateDIBSection(mem, &bi, DIB_RGB_COLORS, &bits, nullptr, 0);
    if (!bmp) {
        ReleaseDC(nullptr, screen);
        DeleteDC(mem);
        return false;
    }
    HGDIOBJ oldBmp = SelectObject(mem, bmp);
    RECT rc = {0, 0, width, height};
    DrawPanel(app, mem, rc);
    SelectObject(mem, oldBmp);

    FILE* f = nullptr;
    bool ok = false;
    if (_wfopen_s(&f, path.c_str(), L"wb") == 0 && f) {
        BITMAPFILEHEADER fh = {};
        BITMAPINFOHEADER ih = bi.bmiHeader;
        fh.bfType = 0x4D42;
        fh.bfOffBits = sizeof(fh) + sizeof(ih);
        fh.bfSize = fh.bfOffBits + (DWORD)(width * height * 4);
        fwrite(&fh, sizeof(fh), 1, f);
        fwrite(&ih, sizeof(ih), 1, f);
        const uint8_t* src = static_cast<const uint8_t*>(bits);
        size_t stride = (size_t)width * 4;
        for (int y = 0; y < height; ++y) {
            fwrite(src + (size_t)y * stride, 1, stride, f);
        }
        fclose(f);
        ok = true;
    }

    DeleteObject(bmp);
    DeleteDC(mem);
    ReleaseDC(nullptr, screen);
    return ok;
}

int RunSelfTest() {
    AllocConsole();
    FILE* dummy = nullptr;
    freopen_s(&dummy, "CONOUT$", "w", stdout);

    wchar_t logPath[MAX_PATH] = {0};
    if (GetTempPathW(MAX_PATH, logPath) != 0) {
        std::wstring p(logPath);
        p += L"jijian_desktop_selftest.log";
        if (_wfopen_s(&g_testLog, p.c_str(), L"wb") != 0) g_testLog = nullptr;
    }

    App& app = g_app;
    app.selftest = true;
    if (!LoadDictionary(app)) {
        TLog(L"SELFTEST FAIL: dict not found");
        return 1;
    }

    WNDCLASSEXW tw = {};
    tw.cbSize = sizeof(tw);
    tw.lpfnWndProc = TargetProc;
    tw.hInstance = GetModuleHandleW(nullptr);
    tw.lpszClassName = kTargetClass;
    RegisterClassExW(&tw);

    HWND target = CreateWindowExW(0, kTargetClass, L"target", WS_OVERLAPPEDWINDOW, 200, 200, 500,
                                  240, nullptr, nullptr, tw.hInstance, nullptr);
    HWND edit = CreateWindowExW(WS_EX_CLIENTEDGE, L"EDIT", L"",
                                WS_CHILD | WS_VISIBLE | WS_VSCROLL | ES_MULTILINE, 10, 10, 460, 180,
                                target, nullptr, tw.hInstance, nullptr);
    ShowWindow(target, SW_SHOW);
    UpdateWindow(target);
    app.selftestEdit = edit;

    app.input = "nihao";
    RefreshCandidates(app);
    TLog(L"candidates for nihao: %u", (unsigned)app.cands.size());
    if (app.cands.empty()) {
        TLog(L"SELFTEST FAIL: no candidates");
        return 1;
    }
    UpdateFonts(app);
    wchar_t shot[MAX_PATH] = {0};
    if (GetTempPathW(MAX_PATH, shot) != 0) {
        std::wstring sp(shot);
        sp += L"jijian_panel.bmp";
        TLog(L"panel bitmap saved: %d", SavePanelBitmap(app, sp, Scale(660), Scale(108)) ? 1 : 0);
    }
    TLog(L"first candidate committed: %ls", app.cands[0].text.c_str());
    Commit(app, 0);
    Sleep(100);

    wchar_t buf[256] = {0};
    GetWindowTextW(edit, buf, 256);
    TLog(L"target text: [%ls]", buf);

    bool pass = (wcsstr(buf, L"你好") != nullptr);
    DestroyWindow(target);
    TLog(L"%ls", pass ? L"SELFTEST PASSED" : L"SELFTEST FAILED");
    return pass ? 0 : 1;
}

}  // namespace

namespace {

// 已在运行的实例：把它的输入条唤出来，然后本进程退出
void ActivateRunningInstance() {
    struct Ctx {
        HWND found;
    } ctx = {nullptr};
    EnumWindows(
        [](HWND hwnd, LPARAM lp) -> BOOL {
            wchar_t cls[64] = {0};
            GetClassNameW(hwnd, cls, 64);
            if (wcscmp(cls, kPanelClass) == 0) {
                reinterpret_cast<Ctx*>(lp)->found = hwnd;
                return FALSE;
            }
            return TRUE;
        },
        reinterpret_cast<LPARAM>(&ctx));
    Log(L"activate existing hwnd=%p", (void*)ctx.found);
    if (ctx.found) {
        // 允许目标进程抢占前台
        AllowSetForegroundWindow(ASFW_ANY);
        PostMessageW(ctx.found, WM_ACTIVATE_PANEL, 0, 0);
    }
}

}  // namespace

int APIENTRY wWinMain(HINSTANCE, HINSTANCE, LPWSTR lpCmdLine, int) {
    if (lpCmdLine && wcsstr(lpCmdLine, L"--selftest")) {
        return RunSelfTest();
    }

    HANDLE instanceMutex = CreateMutexW(nullptr, TRUE, L"Local\\JiJianPinyinSingleton");
    if (instanceMutex && GetLastError() == ERROR_ALREADY_EXISTS) {
        ActivateRunningInstance();
        return 0;
    }

    CoInitializeEx(nullptr, COINIT_APARTMENTTHREADED);
    if (!InitApp(g_app)) {
        MessageBoxW(nullptr, L"字典文件 dict.bin 加载失败，请与程序放在同一目录。", L"极简拼音",
                    MB_ICONERROR);
        return 1;
    }

    // 手动启动（非开机自启、非开机自启参数）时立刻展示一次输入条，确认程序已工作
    if (!lpCmdLine || !wcsstr(lpCmdLine, L"--autostart")) {
        SetTimer(g_app.hwnd, kTimerShowOnce, 250, nullptr);
    }

    MSG msg;
    while (GetMessage(&msg, nullptr, 0, 0)) {
        TranslateMessage(&msg);
        DispatchMessage(&msg);
    }
    CoUninitialize();
    return (int)msg.wParam;
}
