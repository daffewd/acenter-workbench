#include "ime.h"

#include <algorithm>

namespace {

wchar_t PunctuationFor(WPARAM vk) {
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

bool OtherModifiersDown() {
    if (GetKeyState(VK_CONTROL) & 0x8000) return true;
    if (GetKeyState(VK_MENU) & 0x8000) return true;
    if (GetKeyState(VK_LWIN) & 0x8000) return true;
    if (GetKeyState(VK_RWIN) & 0x8000) return true;
    return false;
}

bool ShiftDown() {
    return (GetKeyState(VK_SHIFT) & 0x8000) != 0;
}

bool IsLetter(WPARAM vk) { return vk >= 'A' && vk <= 'Z'; }

}  // namespace

STDMETHODIMP CTextService::OnSetFocus(BOOL fForeground) {
    TipLog("KeySink::OnSetFocus fg=%d", fForeground ? 1 : 0);
    if (!fForeground) {
        if (m_bComposing) {
            _CancelComposition();
        }
        _HideCandidates();
    }
    return S_OK;
}

bool CTextService::_ShouldEatKey(WPARAM vk) const {
    if (vk == VK_PACKET) return false;
    if (OtherModifiersDown()) return false;

    if (m_bComposing) {
        if (IsLetter(vk)) return true;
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
                return true;
            default:
                return vk >= '1' && vk <= '9';
        }
    }

    if (m_bChinese && !ShiftDown()) {
        if (IsLetter(vk)) return true;
        return PunctuationFor(vk) != 0;
    }
    return false;
}

STDMETHODIMP CTextService::OnTestKeyDown(ITfContext* pic, WPARAM wParam, LPARAM /*lParam*/,
                                         BOOL* pfEaten) {
    if (!pfEaten) return E_INVALIDARG;
    *pfEaten = FALSE;
    if (!_EnsureContext(pic)) return S_OK;
    *pfEaten = _ShouldEatKey(wParam) ? TRUE : FALSE;
    if (IsLetter(wParam)) {
        TipLog("test vk=%u eaten=%d chinese=%d composing=%d", (unsigned)wParam, (int)*pfEaten,
               m_bChinese ? 1 : 0, m_bComposing ? 1 : 0);
    }
    return S_OK;
}

STDMETHODIMP CTextService::OnKeyDown(ITfContext* pic, WPARAM wParam, LPARAM lParam, BOOL* pfEaten) {
    if (!pfEaten) return E_INVALIDARG;
    *pfEaten = FALSE;
    if (!_EnsureContext(pic)) return S_OK;

    if (wParam != VK_SHIFT) {
        m_bShiftAlone = false;
    }

    if (m_bComposing) {
        if (_HandleComposingKey(wParam, lParam)) {
            *pfEaten = TRUE;
        } else {
            TipLog("key %u ends composition", (unsigned)wParam);
            _CommitComposition(m_sel, false);
        }
        return S_OK;
    }

    if (OtherModifiersDown()) return S_OK;

    if (IsLetter(wParam)) {
        if (!m_bChinese) return S_OK;
        _StartComposition((char)('a' + (wParam - 'A')));
        *pfEaten = TRUE;
        return S_OK;
    }

    if (wParam == VK_SHIFT) {
        m_bShiftAlone = true;
        return S_OK;
    }

    if (!ShiftDown() && PunctuationFor(wParam)) {
        if (!m_bChinese) return S_OK;
        _HandlePunctuation(wParam);
        *pfEaten = TRUE;
    }
    return S_OK;
}

STDMETHODIMP CTextService::OnTestKeyUp(ITfContext* pic, WPARAM wParam, LPARAM /*lParam*/,
                                       BOOL* pfEaten) {
    if (pfEaten) *pfEaten = FALSE;
    if (wParam != VK_SHIFT) return S_OK;
    _EnsureContext(pic);
    return S_OK;
}

STDMETHODIMP CTextService::OnKeyUp(ITfContext* pic, WPARAM wParam, LPARAM /*lParam*/, BOOL* pfEaten) {
    if (pfEaten) *pfEaten = FALSE;
    if (wParam != VK_SHIFT) return S_OK;
    if (!_EnsureContext(pic)) return S_OK;

    if (m_bShiftAlone && !m_bComposing) {
        m_bShiftAlone = false;
        _ApplyChineseMode(!m_bChinese);
    }
    m_bShiftAlone = false;
    return S_OK;
}

STDMETHODIMP CTextService::OnPreservedKey(ITfContext* /*pic*/, REFGUID /*rguid*/, BOOL* pfEaten) {
    if (pfEaten) *pfEaten = FALSE;
    return S_OK;
}

bool CTextService::_HandleComposingKey(WPARAM vk, LPARAM lParam) {
    const bool repeat = (lParam & (1 << 30)) != 0;

    if (IsLetter(vk)) {
        if (m_input.size() < 48) {
            m_input.push_back((char)('a' + (vk - 'A')));
            m_sel = 0;
            _UpdateComposition();
        }
        return true;
    }

    switch (vk) {
        case VK_SPACE:
            if (!repeat) _CommitComposition(m_sel, false);
            return true;
        case VK_RETURN:
            if (!repeat) _CommitComposition(m_sel, true);
            return true;
        case VK_ESCAPE:
            if (!repeat) _CancelComposition();
            return true;
        case VK_BACK:
            if (!m_input.empty()) {
                m_input.pop_back();
                m_sel = 0;
                if (m_input.empty()) {
                    _CancelComposition();
                } else {
                    _UpdateComposition();
                }
            }
            return true;
        case VK_LEFT:
            _MoveSelection(-1);
            return true;
        case VK_RIGHT:
            _MoveSelection(1);
            return true;
        case VK_UP:
        case VK_PRIOR:
        case VK_OEM_MINUS:
        case VK_OEM_4:
            _ChangePage(-1);
            return true;
        case VK_DOWN:
        case VK_NEXT:
        case VK_OEM_PLUS:
        case VK_OEM_6:
        case VK_OEM_COMMA:
        case VK_OEM_PERIOD:
            _ChangePage(1);
            return true;
        default:
            break;
    }

    if (vk >= '1' && vk <= '9') {
        if (!repeat) {
            int index = (m_sel / IME_PAGE_SIZE) * IME_PAGE_SIZE + (int)(vk - '1');
            if (index >= 0 && index < (int)m_candidates.size()) {
                _CommitComposition(index, false);
            }
        }
        return true;
    }
    return false;
}

void CTextService::_HandlePunctuation(WPARAM vk) {
    wchar_t ch = PunctuationFor(vk);
    if (ch) {
        _CommitText(std::wstring(1, ch));
    }
}

void CTextService::_MoveSelection(int delta) {
    if (m_candidates.empty()) return;
    const int count = (int)m_candidates.size();
    const int page = m_sel / IME_PAGE_SIZE;
    int next = m_sel + delta;
    if (next < page * IME_PAGE_SIZE) next = page * IME_PAGE_SIZE;
    if (next >= std::min(count, (page + 1) * IME_PAGE_SIZE)) {
        next = std::min(count, (page + 1) * IME_PAGE_SIZE) - 1;
    }
    m_sel = std::max(0, std::min(count - 1, next));
    _ShowCandidates();
}

bool CTextService::_ChangePage(int step) {
    if (m_candidates.empty()) return false;
    const int count = (int)m_candidates.size();
    const int pageCount = (count + IME_PAGE_SIZE - 1) / IME_PAGE_SIZE;
    const int page = m_sel / IME_PAGE_SIZE;
    int target = page + step;
    if (target < 0) target = pageCount - 1;
    if (target >= pageCount) target = 0;
    m_sel = target * IME_PAGE_SIZE;
    _ShowCandidates();
    return true;
}
