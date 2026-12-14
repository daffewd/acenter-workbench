#include "ime.h"

#include <windowsx.h>

#include <algorithm>

namespace {
const wchar_t kClassName[] = L"JiJianPinyinCandWnd";

LRESULT CALLBACK CandWndProc(HWND hwnd, UINT msg, WPARAM wp, LPARAM lp) {
    CandidateWindow* self = reinterpret_cast<CandidateWindow*>(GetWindowLongPtrW(hwnd, GWLP_USERDATA));
    if (msg == WM_NCCREATE) {
        CREATESTRUCTW* cs = reinterpret_cast<CREATESTRUCTW*>(lp);
        self = static_cast<CandidateWindow*>(cs->lpCreateParams);
        SetWindowLongPtrW(hwnd, GWLP_USERDATA, reinterpret_cast<LONG_PTR>(self));
    }
    if (self) {
        return self->HandleMessage(hwnd, msg, wp, lp);
    }
    return DefWindowProcW(hwnd, msg, wp, lp);
}
}  // namespace

CandidateWindow::CandidateWindow() = default;

CandidateWindow::~CandidateWindow() {
    Destroy();
}

bool CandidateWindow::Create() {
    if (m_hwnd) return true;
    WNDCLASSEXW wc = {};
    wc.cbSize = sizeof(wc);
    wc.style = CS_DROPSHADOW;
    wc.lpfnWndProc = CandWndProc;
    wc.hInstance = g_hInstance;
    wc.hCursor = LoadCursorW(nullptr, IDC_ARROW);
    wc.hbrBackground = nullptr;
    wc.lpszClassName = kClassName;
    RegisterClassExW(&wc);  // 已注册时忽略失败

    m_hwnd = CreateWindowExW(WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE | WS_EX_TOPMOST,
                             kClassName, L"", WS_POPUP,
                             0, 0, 0, 0, nullptr, nullptr, g_hInstance, this);
    if (!m_hwnd) return false;
    TipLog("CandWnd::Create ok hwnd=%p", (void*)m_hwnd);
    m_dpi = 96;
    HMODULE user32 = GetModuleHandleW(L"user32.dll");
    if (user32) {
        typedef UINT(WINAPI * GetDpiForWindowFn)(HWND);
        auto fn = reinterpret_cast<GetDpiForWindowFn>(GetProcAddress(user32, "GetDpiForWindow"));
        if (fn) {
            UINT d = fn(m_hwnd);
            if (d >= 72 && d <= 480) m_dpi = (int)d;
        }
    }
    ApplyFont(m_dpi);
    return true;
}

void CandidateWindow::Destroy() {
    ReleaseFont();
    if (m_hwnd) {
        SetWindowLongPtrW(m_hwnd, GWLP_USERDATA, 0);
        DestroyWindow(m_hwnd);
        m_hwnd = nullptr;
    }
    m_bVisible = false;
    m_owner = nullptr;
    m_display.clear();
}

void CandidateWindow::ApplyFont(int dpi) {
    ReleaseFont();
    int height = -MulDiv(18, dpi, 96);
    m_font = CreateFontW(height, 0, 0, 0, FW_NORMAL, FALSE, FALSE, FALSE, DEFAULT_CHARSET,
                         OUT_DEFAULT_PRECIS, CLIP_DEFAULT_PRECIS, CLEARTYPE_QUALITY,
                         DEFAULT_PITCH | FF_DONTCARE, L"Microsoft YaHei UI");
}

void CandidateWindow::ReleaseFont() {
    if (m_font) {
        DeleteObject(m_font);
        m_font = nullptr;
    }
}

void CandidateWindow::Show(CTextService* owner, const std::vector<Candidate>& items, int selIndex,
                           const RECT& caret) {
    if (!m_hwnd || items.empty()) {
        TipLog("CandWnd::Show early hwnd=%p items=%u", (void*)m_hwnd, (unsigned)items.size());
        Hide();
        return;
    }
    m_owner = owner;
    m_pageStart = (selIndex / IME_PAGE_SIZE) * IME_PAGE_SIZE;
    m_selLocal = selIndex - m_pageStart;
    m_pageIndex = m_pageStart / IME_PAGE_SIZE;
    m_pageCount = ((int)items.size() + IME_PAGE_SIZE - 1) / IME_PAGE_SIZE;
    if (m_selLocal < 0 || m_selLocal >= IME_PAGE_SIZE) m_selLocal = 0;

    m_display.clear();
    for (int i = m_pageStart; i < (int)items.size() && i < m_pageStart + IME_PAGE_SIZE; ++i) {
        m_display.push_back(items[(size_t)i].text);
    }

    HDC screen = GetDC(nullptr);
    HDC dc = CreateCompatibleDC(screen);
    HGDIOBJ old = SelectObject(dc, m_font);
    int padding = MulDiv(10, m_dpi, 96);
    int gap = MulDiv(18, m_dpi, 96);
    int indexWidth = MulDiv(16, m_dpi, 96);
    int total = padding;
    for (size_t i = 0; i < m_display.size(); ++i) {
        SIZE sz = {};
        GetTextExtentPoint32W(dc, m_display[i].c_str(), (int)m_display[i].size(), &sz);
        int itemW = indexWidth + sz.cx;
        m_itemRects[i].left = total;
        m_itemRects[i].top = padding / 2;
        m_itemRects[i].right = total + itemW;
        m_itemRects[i].bottom = padding / 2 + sz.cy + MulDiv(6, m_dpi, 96);
        total += itemW + gap;
    }
    int pageWidth = 0;
    if (m_pageCount > 1) {
        wchar_t page[32];
        wsprintfW(page, L"%d/%d", m_pageIndex + 1, m_pageCount);
        SIZE sz = {};
        GetTextExtentPoint32W(dc, page, (int)wcslen(page), &sz);
        pageWidth = sz.cx + gap;
    }
    SelectObject(dc, old);
    DeleteDC(dc);
    ReleaseDC(nullptr, screen);

    m_width = total - gap + padding;
    if (m_pageCount > 1) m_width += pageWidth;
    m_height = MulDiv(18, m_dpi, 96) + padding + MulDiv(6, m_dpi, 96);

    int x = caret.left;
    int y = caret.bottom + MulDiv(4, m_dpi, 96);
    MONITORINFO mi = {};
    mi.cbSize = sizeof(mi);
    HMONITOR mon = MonitorFromRect(&caret, MONITOR_DEFAULTTONEAREST);
    if (mon && GetMonitorInfoW(mon, &mi)) {
        if (x + m_width > mi.rcWork.right) x = mi.rcWork.right - m_width;
        if (x < mi.rcWork.left) x = mi.rcWork.left;
        if (y + m_height > mi.rcWork.bottom) {
            y = caret.top - m_height - MulDiv(4, m_dpi, 96);
        }
        if (y < mi.rcWork.top) y = mi.rcWork.top;
    }

    BOOL ok = SetWindowPos(m_hwnd, HWND_TOPMOST, x, y, m_width, m_height,
                           SWP_NOACTIVATE | SWP_SHOWWINDOW);
    m_bVisible = true;
    TipLog("CandWnd::Show hwnd=%p pos=%d,%d size=%dx%d ok=%d err=%lu visible=%d", (void*)m_hwnd, x,
           y, m_width, m_height, ok ? 1 : 0, GetLastError(), IsWindowVisible(m_hwnd) ? 1 : 0);
    InvalidateRect(m_hwnd, nullptr, TRUE);
    UpdateWindow(m_hwnd);
}

void CandidateWindow::Hide() {
    if (m_hwnd) ShowWindow(m_hwnd, SW_HIDE);
    m_bVisible = false;
}

void CandidateWindow::Paint(HWND hwnd) {
    PAINTSTRUCT ps;
    HDC dc = BeginPaint(hwnd, &ps);
    RECT rc;
    GetClientRect(hwnd, &rc);

    HDC mem = CreateCompatibleDC(dc);
    HBITMAP bmp = CreateCompatibleBitmap(dc, rc.right, rc.bottom);
    HGDIOBJ oldBmp = SelectObject(mem, bmp);
    HGDIOBJ oldFont = SelectObject(mem, m_font);

    HBRUSH bg = CreateSolidBrush(RGB(250, 250, 250));
    FillRect(mem, &rc, bg);
    DeleteObject(bg);

    HPEN border = CreatePen(PS_SOLID, 1, RGB(200, 200, 200));
    HGDIOBJ oldPen = SelectObject(mem, border);
    HBRUSH hollow = static_cast<HBRUSH>(GetStockObject(HOLLOW_BRUSH));
    HGDIOBJ oldBrush = SelectObject(mem, hollow);
    Rectangle(mem, 0, 0, rc.right, rc.bottom);
    SelectObject(mem, oldPen);
    SelectObject(mem, oldBrush);
    DeleteObject(border);

    SetBkMode(mem, TRANSPARENT);
    wchar_t num[8];
    for (size_t i = 0; i < m_display.size(); ++i) {
        RECT item = m_itemRects[i];
        bool selected = ((int)i == m_selLocal);
        if (selected) {
            HBRUSH selBrush = CreateSolidBrush(RGB(45, 108, 223));
            HGDIOBJ ob = SelectObject(mem, selBrush);
            HGDIOBJ op = SelectObject(mem, GetStockObject(NULL_PEN));
            RoundRect(mem, item.left - 2, item.top - 1, item.right + 2, item.bottom + 1,
                      MulDiv(6, m_dpi, 96), MulDiv(6, m_dpi, 96));
            SelectObject(mem, ob);
            SelectObject(mem, op);
            DeleteObject(selBrush);
            SetTextColor(mem, RGB(255, 255, 255));
        } else {
            SetTextColor(mem, RGB(30, 30, 30));
        }

        wsprintfW(num, L"%d", (int)i + 1);
        RECT nr = item;
        nr.right = nr.left + MulDiv(16, m_dpi, 96);
        DrawTextW(mem, num, -1, &nr, DT_LEFT | DT_VCENTER | DT_SINGLELINE);

        RECT tr = item;
        tr.left = nr.right;
        DrawTextW(mem, m_display[i].c_str(), (int)m_display[i].size(), &tr,
                  DT_LEFT | DT_VCENTER | DT_SINGLELINE | DT_NOPREFIX);
    }

    if (m_pageCount > 1) {
        wchar_t page[32];
        wsprintfW(page, L"%d/%d", m_pageIndex + 1, m_pageCount);
        RECT pr = rc;
        pr.left = rc.right - MulDiv(60, m_dpi, 96);
        SetTextColor(mem, RGB(120, 120, 120));
        DrawTextW(mem, page, -1, &pr, DT_RIGHT | DT_VCENTER | DT_SINGLELINE);
    }

    SelectObject(mem, oldFont);
    SelectObject(mem, oldBmp);
    BitBlt(dc, 0, 0, rc.right, rc.bottom, mem, 0, 0, SRCCOPY);

    DeleteObject(bmp);
    DeleteDC(mem);
    EndPaint(hwnd, &ps);
}

int CandidateWindow::HitTest(int x, int y) const {
    for (int i = 0; i < (int)m_display.size(); ++i) {
        const RECT& r = m_itemRects[i];
        if (x >= r.left - 2 && x <= r.right + 2 && y >= r.top && y <= r.bottom) {
            return i;
        }
    }
    return -1;
}

LRESULT CandidateWindow::HandleMessage(HWND hwnd, UINT msg, WPARAM wp, LPARAM lp) {
    switch (msg) {
        case WM_MOUSEACTIVATE:
            return MA_NOACTIVATE;
        case WM_ERASEBKGND:
            return 1;
        case WM_PAINT:
            Paint(hwnd);
            return 0;
        case WM_LBUTTONUP: {
            int idx = HitTest(GET_X_LPARAM(lp), GET_Y_LPARAM(lp));
            if (idx >= 0 && m_owner) {
                m_owner->SelectCandidate(m_pageStart + idx);
            }
            return 0;
        }
        case WM_DESTROY:
            m_hwnd = nullptr;
            m_bVisible = false;
            return 0;
        default:
            break;
    }
    return DefWindowProcW(hwnd, msg, wp, lp);
}
