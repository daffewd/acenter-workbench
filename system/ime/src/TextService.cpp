#include "ime.h"

#include <algorithm>
#include <cstdarg>
#include <cstdio>
#include <new>

// ---------------- 基础工具 ----------------

std::wstring Utf8ToWide(const std::string& s) {
    if (s.empty()) return std::wstring();
    int n = MultiByteToWideChar(CP_UTF8, 0, s.c_str(), (int)s.size(), nullptr, 0);
    std::wstring w((size_t)n, L'\0');
    MultiByteToWideChar(CP_UTF8, 0, s.c_str(), (int)s.size(), &w[0], n);
    return w;
}

std::string WideToUtf8(const std::wstring& s) {
    if (s.empty()) return std::string();
    int n = WideCharToMultiByte(CP_UTF8, 0, s.c_str(), (int)s.size(), nullptr, 0, nullptr, nullptr);
    std::string out((size_t)n, '\0');
    WideCharToMultiByte(CP_UTF8, 0, s.c_str(), (int)s.size(), &out[0], n, nullptr, nullptr);
    return out;
}

std::wstring GetModuleDir() {
    wchar_t path[MAX_PATH] = {0};
    GetModuleFileNameW(g_hInstance, path, MAX_PATH);
    std::wstring p(path);
    size_t pos = p.find_last_of(L"\\/");
    return pos == std::wstring::npos ? p : p.substr(0, pos);
}

void TipLog(const char* fmt, ...) {
    static char procName[MAX_PATH] = {0};
    if (!procName[0]) {
        wchar_t exe[MAX_PATH] = {0};
        GetModuleFileNameW(nullptr, exe, MAX_PATH);
        const wchar_t* base = wcsrchr(exe, L'\\');
        WideCharToMultiByte(CP_UTF8, 0, base ? base + 1 : exe, -1, procName, MAX_PATH, nullptr,
                            nullptr);
    }
    wchar_t dir[MAX_PATH] = {0};
    if (GetTempPathW(MAX_PATH, dir) == 0) return;
    std::wstring path(dir);
    path += L"jijian_ime_tip.log";
    FILE* file = nullptr;
    if (_wfopen_s(&file, path.c_str(), L"ab") != 0 || !file) return;
    fprintf(file, "[%lu %s] ", GetCurrentProcessId(), procName);
    va_list ap;
    va_start(ap, fmt);
    vfprintf(file, fmt, ap);
    va_end(ap);
    fputc('\n', file);
    fclose(file);
}

namespace {

class CSession : public ITfEditSession {
public:
    explicit CSession(std::function<HRESULT(TfEditCookie)> fn) : m_ref(1), m_fn(std::move(fn)) {}

    STDMETHODIMP QueryInterface(REFIID riid, void** ppv) override {
        if (!ppv) return E_INVALIDARG;
        if (riid == IID_IUnknown || riid == IID_ITfEditSession) {
            *ppv = static_cast<ITfEditSession*>(this);
            AddRef();
            return S_OK;
        }
        *ppv = nullptr;
        return E_NOINTERFACE;
    }
    STDMETHODIMP_(ULONG) AddRef() override { return InterlockedIncrement(&m_ref); }
    STDMETHODIMP_(ULONG) Release() override {
        LONG r = InterlockedDecrement(&m_ref);
        if (r == 0) delete this;
        return r;
    }
    STDMETHODIMP DoEditSession(TfEditCookie ec) override { return m_fn(ec); }

private:
    LONG m_ref;
    std::function<HRESULT(TfEditCookie)> m_fn;
};

}  // namespace

// ---------------- 生命周期 ----------------

CTextService::CTextService() {
    InterlockedIncrement(&g_cObjects);
}

CTextService::~CTextService() {
    if (m_pComposition) {
        m_pComposition->Release();
        m_pComposition = nullptr;
    }
    if (m_pContext) {
        m_pContext->Release();
        m_pContext = nullptr;
    }
    if (m_pThreadMgr) {
        m_pThreadMgr->Release();
        m_pThreadMgr = nullptr;
    }
    InterlockedDecrement(&g_cObjects);
}

STDMETHODIMP CTextService::QueryInterface(REFIID riid, void** ppv) {
    if (!ppv) return E_INVALIDARG;
    if (riid == IID_IUnknown || riid == IID_ITfTextInputProcessor || riid == IID_ITfTextInputProcessorEx) {
        *ppv = static_cast<ITfTextInputProcessorEx*>(this);
    } else if (riid == IID_ITfThreadMgrEventSink) {
        *ppv = static_cast<ITfThreadMgrEventSink*>(this);
    } else if (riid == IID_ITfThreadFocusSink) {
        *ppv = static_cast<ITfThreadFocusSink*>(this);
    } else if (riid == IID_ITfKeyEventSink) {
        *ppv = static_cast<ITfKeyEventSink*>(this);
    } else if (riid == IID_ITfCompositionSink) {
        *ppv = static_cast<ITfCompositionSink*>(this);
    } else if (riid == IID_ITfCompartmentEventSink) {
        *ppv = static_cast<ITfCompartmentEventSink*>(this);
    } else if (riid == IID_ITfLangBarItemButton || riid == IID_ITfLangBarItem) {
        *ppv = static_cast<ITfLangBarItemButton*>(this);
    } else if (riid == IID_ITfLangBarItemSink) {
        *ppv = static_cast<ITfLangBarItemSink*>(this);
    } else if (riid == IID_ITfDisplayAttributeProvider) {
        *ppv = static_cast<ITfDisplayAttributeProvider*>(this);
    } else {
        *ppv = nullptr;
        return E_NOINTERFACE;
    }
    AddRef();
    return S_OK;
}

STDMETHODIMP_(ULONG) CTextService::AddRef() {
    return (ULONG)InterlockedIncrement(&m_cRef);
}

STDMETHODIMP_(ULONG) CTextService::Release() {
    LONG r = InterlockedDecrement(&m_cRef);
    if (r == 0) delete this;
    return (ULONG)r;
}

STDMETHODIMP CTextService::Activate(ITfThreadMgr* ptim, TfClientId tid) {
    return ActivateEx(ptim, tid, 0);
}

STDMETHODIMP CTextService::ActivateEx(ITfThreadMgr* ptim, TfClientId tid, DWORD dwFlags) {
    if (!ptim) return E_INVALIDARG;
    m_pThreadMgr = ptim;
    m_pThreadMgr->AddRef();
    m_tid = tid;

    ITfSource* src = nullptr;
    if (SUCCEEDED(ptim->QueryInterface(IID_ITfSource, (void**)&src))) {
        src->AdviseSink(IID_ITfThreadMgrEventSink, static_cast<ITfThreadMgrEventSink*>(this),
                        &m_dwThreadMgrCookie);
        src->AdviseSink(IID_ITfThreadFocusSink, static_cast<ITfThreadFocusSink*>(this),
                        &m_dwThreadFocusCookie);
        src->Release();
    }

    ITfKeystrokeMgr* km = nullptr;
    HRESULT hrKey = E_FAIL;
    if (SUCCEEDED(ptim->QueryInterface(IID_ITfKeystrokeMgr, (void**)&km))) {
        ITfKeyEventSink* sink = nullptr;
        if (SUCCEEDED(QueryInterface(IID_ITfKeyEventSink, (void**)&sink))) {
            hrKey = km->AdviseKeyEventSink(tid, sink, TRUE);
            sink->Release();
        }
        if (SUCCEEDED(hrKey)) {
            m_bKeySinkAdvised = true;
        }
        km->Release();
    }

    if (!m_bKeySinkAdvised) {
        TipLog("ActivateEx failed, key sink hr=0x%08X", (unsigned)hrKey);
        Deactivate();
        return hrKey;
    }

    _AdviseLangBarItem();

    ITfCategoryMgr* catMgr = nullptr;
    if (SUCCEEDED(CoCreateInstance(CLSID_TF_CategoryMgr, nullptr, CLSCTX_INPROC_SERVER,
                                   IID_ITfCategoryMgr, (void**)&catMgr)) &&
        catMgr) {
        catMgr->RegisterGUID(GUID_JiJianPinyin_DisplayAttr, &m_gaDisplayAttr);
        catMgr->Release();
    }

    bool loaded = m_dict.Load(GetModuleDir() + L"\\dict.bin");
    bool candCreated = m_candWnd.Create();
    TipLog("ActivateEx ok flags=0x%X dict=%d candwnd=%d langbar=%d", (unsigned)dwFlags,
           loaded ? 1 : 0, candCreated ? 1 : 0, m_dwLangBarCookie != TF_INVALID_COOKIE ? 1 : 0);
    return S_OK;
}

STDMETHODIMP CTextService::Deactivate() {
    TipLog("Deactivate");
    if (m_pComposition) {
        _CancelComposition();
    }
    _HideCandidates();

    if (m_pThreadMgr && m_bKeySinkAdvised) {
        ITfKeystrokeMgr* km = nullptr;
        if (SUCCEEDED(m_pThreadMgr->QueryInterface(IID_ITfKeystrokeMgr, (void**)&km))) {
            km->UnadviseKeyEventSink(m_tid);
            km->Release();
        }
        m_bKeySinkAdvised = false;
    }

    _UnadviseLangBarItem();
    _ReleaseCompartment();

    if (m_pThreadMgr) {
        ITfSource* src = nullptr;
        if (SUCCEEDED(m_pThreadMgr->QueryInterface(IID_ITfSource, (void**)&src))) {
            if (m_dwThreadMgrCookie != TF_INVALID_COOKIE) {
                src->UnadviseSink(m_dwThreadMgrCookie);
                m_dwThreadMgrCookie = TF_INVALID_COOKIE;
            }
            if (m_dwThreadFocusCookie != TF_INVALID_COOKIE) {
                src->UnadviseSink(m_dwThreadFocusCookie);
                m_dwThreadFocusCookie = TF_INVALID_COOKIE;
            }
            src->Release();
        }
    }

    if (m_pComposition) {
        m_pComposition->Release();
        m_pComposition = nullptr;
    }
    if (m_pContext) {
        m_pContext->Release();
        m_pContext = nullptr;
    }
    if (m_pThreadMgr) {
        m_pThreadMgr->Release();
        m_pThreadMgr = nullptr;
    }
    m_candWnd.Destroy();
    _ResetState();
    return S_OK;
}

// ---------------- 焦点与上下文 ----------------

STDMETHODIMP CTextService::OnInitDocumentMgr(ITfDocumentMgr*) { return S_OK; }
STDMETHODIMP CTextService::OnUninitDocumentMgr(ITfDocumentMgr*) { return S_OK; }

STDMETHODIMP CTextService::OnSetFocus(ITfDocumentMgr* pdimFocus, ITfDocumentMgr* /*pdimPrevFocus*/) {
    TipLog("ThreadMgr::OnSetFocus dim=%p", (void*)pdimFocus);
    if (m_pComposition) {
        _CancelComposition();
    }
    _HideCandidates();
    _ReleaseCompartment();

    if (m_pContext) {
        m_pContext->Release();
        m_pContext = nullptr;
    }
    if (pdimFocus) {
        pdimFocus->GetTop(&m_pContext);
    }
    if (m_pContext) {
        _InitCompartment();
    }
    return S_OK;
}

STDMETHODIMP CTextService::OnPushContext(ITfContext* pic) {
    TipLog("ThreadMgr::OnPushContext ctx=%p", (void*)pic);
    if (!pic) return S_OK;
    if (m_pContext != pic) {
        _ReleaseCompartment();
        if (m_pContext) m_pContext->Release();
        m_pContext = pic;
        m_pContext->AddRef();
        _InitCompartment();
    }
    return S_OK;
}

STDMETHODIMP CTextService::OnPopContext(ITfContext* pic) {
    TipLog("ThreadMgr::OnPopContext ctx=%p", (void*)pic);
    if (m_pContext == pic) {
        _ReleaseCompartment();
        if (m_bComposing) {
            _CancelComposition();
        }
        m_pContext->Release();
        m_pContext = nullptr;
    }
    return S_OK;
}

STDMETHODIMP CTextService::OnSetThreadFocus() {
    TipLog("ThreadFocus::OnSet");
    return S_OK;
}

STDMETHODIMP CTextService::OnKillThreadFocus() {
    TipLog("ThreadFocus::OnKill");
    if (m_bComposing) {
        _CancelComposition();
    }
    _HideCandidates();
    return S_OK;
}

// ---------------- 输入模式 ----------------

void CTextService::_InitCompartment() {
    if (!m_pContext || m_pCompartment) return;
    ITfCompartmentMgr* mgr = nullptr;
    if (FAILED(m_pContext->QueryInterface(IID_ITfCompartmentMgr, (void**)&mgr)) || !mgr) return;

    ITfCompartment* comp = nullptr;
    if (SUCCEEDED(mgr->GetCompartment(GUID_COMPARTMENT_KEYBOARD_OPENCLOSE, &comp)) && comp) {
        m_pCompartment = comp;
        ITfSource* src = nullptr;
        if (SUCCEEDED(comp->QueryInterface(IID_ITfSource, (void**)&src)) && src) {
            src->AdviseSink(IID_ITfCompartmentEventSink, static_cast<ITfCompartmentEventSink*>(this),
                            &m_dwCompartmentCookie);
            src->Release();
        }
        // 激活时以中文模式为准，并把状态写回 compartment（宿主可能默认成英文）
        _WriteCompartment(m_bChinese);
    }
    mgr->Release();
}

void CTextService::_ReleaseCompartment() {
    if (m_pCompartment) {
        if (m_dwCompartmentCookie != TF_INVALID_COOKIE) {
            ITfSource* src = nullptr;
            if (SUCCEEDED(m_pCompartment->QueryInterface(IID_ITfSource, (void**)&src)) && src) {
                src->UnadviseSink(m_dwCompartmentCookie);
                src->Release();
            }
            m_dwCompartmentCookie = TF_INVALID_COOKIE;
        }
        m_pCompartment->Release();
        m_pCompartment = nullptr;
    }
}

void CTextService::_SyncChineseMode() {
    if (!m_pCompartment) return;
    VARIANT var;
    VariantInit(&var);
    if (SUCCEEDED(m_pCompartment->GetValue(&var)) && var.vt == VT_I4) {
        bool chinese = var.vt == VT_I4 && var.lVal != 0;
        if (chinese != m_bChinese) {
            m_bChinese = chinese;
            _RefreshLangBarItem();
        }
    }
    VariantClear(&var);
}

void CTextService::_WriteCompartment(bool chinese) {
    if (!m_pCompartment) return;
    m_bUpdatingCompartment = true;
    VARIANT var;
    VariantInit(&var);
    var.vt = VT_I4;
    var.lVal = chinese ? 1 : 0;
    m_pCompartment->SetValue(m_tid, &var);
    m_bUpdatingCompartment = false;
}

void CTextService::_ApplyChineseMode(bool chinese) {
    bool changed = (m_bChinese != chinese);
    m_bChinese = chinese;
    if (changed) {
        TipLog("mode -> %s", chinese ? "chinese" : "english");
    }
    if (changed) {
        _WriteCompartment(chinese);
    }
    _RefreshLangBarItem();
}

void CTextService::ToggleChinese() {
    _ApplyChineseMode(!m_bChinese);
}

STDMETHODIMP CTextService::OnChange(REFGUID rguid) {
    if (IsEqualGUID(rguid, GUID_COMPARTMENT_KEYBOARD_OPENCLOSE)) {
        if (!m_bUpdatingCompartment) {
            _SyncChineseMode();
        }
    }
    return S_OK;
}

// ---------------- 组字 ----------------

HRESULT CTextService::_RequestSession(const std::function<HRESULT(TfEditCookie)>& fn) {
    if (!m_pThreadMgr || !m_pContext) return E_FAIL;
    CSession* session = new (std::nothrow) CSession(fn);
    if (!session) return E_OUTOFMEMORY;
    HRESULT hrSession = S_OK;
    HRESULT hr = m_pContext->RequestEditSession(m_tid, session, TF_ES_SYNC | TF_ES_READWRITE,
                                                &hrSession);
    session->Release();
    if (FAILED(hr)) {
        TipLog("RequestEditSession failed hr=0x%08X", (unsigned)hr);
        return hr;
    }
    if (FAILED(hrSession)) {
        TipLog("DoEditSession failed hr=0x%08X", (unsigned)hrSession);
    }
    return hrSession;
}

bool CTextService::_EnsureContext(ITfContext* pic) {
    if (!pic) return m_pContext != nullptr;
    if (m_pContext != pic) {
        _ReleaseCompartment();
        if (m_pContext) m_pContext->Release();
        m_pContext = pic;
        m_pContext->AddRef();
        _InitCompartment();
        TipLog("adopt context %p", (void*)pic);
    }
    return true;
}

void CTextService::_UpdateCaretRect(TfEditCookie ec, ITfRange* range) {
    if (!m_pContext || !range) return;
    ITfContextView* view = nullptr;
    if (SUCCEEDED(m_pContext->GetActiveView(&view)) && view) {
        RECT rc = {};
        BOOL clipped = FALSE;
        if (SUCCEEDED(view->GetTextExt(ec, range, &rc, &clipped))) {
            if (rc.bottom > rc.top) {
                m_rcCaret = rc;
            }
        }
        view->Release();
    }
}

void CTextService::_SetDisplayAttribute(TfEditCookie ec, ITfRange* range) {
    if (!m_pContext || !range || m_gaDisplayAttr == TF_INVALID_GUIDATOM) return;
    ITfProperty* prop = nullptr;
    if (FAILED(m_pContext->GetProperty(GUID_PROP_ATTRIBUTE, &prop)) || !prop) return;
    VARIANT var;
    VariantInit(&var);
    var.vt = VT_I4;
    var.lVal = (LONG)m_gaDisplayAttr;
    prop->SetValue(ec, range, &var);
    prop->Release();
}

void CTextService::_StartComposition(char ch) {
    if (m_pComposition) {
        _CancelComposition();
    }
    m_bComposing = true;
    m_input.assign(1, ch);
    m_sel = 0;
    m_candidates.clear();

    HRESULT hr = _RequestSession([this](TfEditCookie ec) -> HRESULT {
        TF_SELECTION sel = {};
        ULONG fetched = 0;
        HRESULT hr = m_pContext->GetSelection(ec, TF_DEFAULT_SELECTION, 1, &sel, &fetched);
        if (FAILED(hr) || fetched != 1) {
            return FAILED(hr) ? hr : E_FAIL;
        }
        ITfContextComposition* composer = nullptr;
        hr = m_pContext->QueryInterface(IID_ITfContextComposition, (void**)&composer);
        if (FAILED(hr) || !composer) {
            sel.range->Release();
            return FAILED(hr) ? hr : E_NOINTERFACE;
        }
        ITfComposition* composition = nullptr;
        hr = composer->StartComposition(ec, sel.range, static_cast<ITfCompositionSink*>(this),
                                        &composition);
        sel.range->Release();
        if (SUCCEEDED(hr) && composition) {
            ITfRange* range = nullptr;
            if (SUCCEEDED(composition->GetRange(&range)) && range) {
                std::wstring text = Utf8ToWide(m_input);
                range->SetText(ec, 0, text.c_str(), (LONG)text.size());
                _SetDisplayAttribute(ec, range);
                range->Collapse(ec, TF_ANCHOR_END);
                _UpdateCaretRect(ec, range);
                range->Release();
            }
            m_pComposition = composition;
        }
        composer->Release();
        return hr;
    });

    if (FAILED(hr) || !m_pComposition) {
        TipLog("StartComposition failed hr=0x%08X", (unsigned)hr);
        _ResetState();
        _HideCandidates();
        return;
    }
    _RefreshCandidates();
    _ShowCandidates();
}

void CTextService::_UpdateComposition() {
    if (!m_pComposition) return;
    HRESULT hr = _RequestSession([this](TfEditCookie ec) -> HRESULT {
        if (!m_pComposition) return E_FAIL;
        ITfRange* range = nullptr;
        HRESULT hr = m_pComposition->GetRange(&range);
        if (FAILED(hr) || !range) return FAILED(hr) ? hr : E_FAIL;
        std::wstring text = Utf8ToWide(m_input);
        hr = range->SetText(ec, 0, text.c_str(), (LONG)text.size());
        if (SUCCEEDED(hr)) {
            _SetDisplayAttribute(ec, range);
            range->Collapse(ec, TF_ANCHOR_END);
            _UpdateCaretRect(ec, range);
        }
        range->Release();
        return hr;
    });
    if (FAILED(hr)) {
        _ResetState();
        _HideCandidates();
        return;
    }
    _RefreshCandidates();
    _ShowCandidates();
}

void CTextService::_CommitComposition(int index, bool raw) {
    if (!m_pComposition) {
        _ResetState();
        _HideCandidates();
        return;
    }
    const std::string key = m_input;
    std::wstring text;
    if (!raw && index >= 0 && index < (int)m_candidates.size()) {
        text = m_candidates[index].text;
    } else {
        text = Utf8ToWide(m_input);
    }

    HRESULT hr = _RequestSession([this, text](TfEditCookie ec) -> HRESULT {
        if (!m_pComposition) return E_FAIL;
        ITfRange* range = nullptr;
        HRESULT hr = m_pComposition->GetRange(&range);
        if (FAILED(hr) || !range) return FAILED(hr) ? hr : E_FAIL;
        hr = range->SetText(ec, 0, text.c_str(), (LONG)text.size());
        range->Release();
        if (SUCCEEDED(hr)) {
            hr = m_pComposition->EndComposition(ec);
        }
        if (m_pComposition) {
            m_pComposition->Release();
            m_pComposition = nullptr;
        }
        return hr;
    });

    _HideCandidates();
    _ResetState();
    if (m_pComposition) {
        m_pComposition->Release();
        m_pComposition = nullptr;
    }
    if (SUCCEEDED(hr) && !text.empty() && !raw) {
        m_dict.Learn(text, key);
        m_dict.SaveUser();
    }
}

void CTextService::_CancelComposition() {
    if (!m_pComposition) {
        _ResetState();
        _HideCandidates();
        return;
    }
    _RequestSession([this](TfEditCookie ec) -> HRESULT {
        if (!m_pComposition) return E_FAIL;
        ITfRange* range = nullptr;
        HRESULT hr = m_pComposition->GetRange(&range);
        if (SUCCEEDED(hr) && range) {
            range->SetText(ec, 0, L"", 0);
            range->Release();
        }
        hr = m_pComposition->EndComposition(ec);
        if (m_pComposition) {
            m_pComposition->Release();
            m_pComposition = nullptr;
        }
        return hr;
    });
    _HideCandidates();
    _ResetState();
    if (m_pComposition) {
        m_pComposition->Release();
        m_pComposition = nullptr;
    }
}

void CTextService::_CommitText(const std::wstring& text) {
    if (text.empty()) return;
    _RequestSession([this, text](TfEditCookie ec) -> HRESULT {
        TF_SELECTION sel = {};
        ULONG fetched = 0;
        HRESULT hr = m_pContext->GetSelection(ec, TF_DEFAULT_SELECTION, 1, &sel, &fetched);
        if (FAILED(hr)) return hr;
        if (fetched != 1) return E_FAIL;
        hr = sel.range->SetText(ec, 0, text.c_str(), (LONG)text.size());
        if (SUCCEEDED(hr)) {
            sel.range->Collapse(ec, TF_ANCHOR_END);
        }
        sel.range->Release();
        return hr;
    });
}

void CTextService::_RefreshCandidates() {
    m_candidates = m_dict.Query(m_input, 50);
    if (m_candidates.empty()) {
        m_sel = 0;
    } else if (m_sel >= (int)m_candidates.size()) {
        m_sel = 0;
    }
}

void CTextService::_ShowCandidates() {
    if (!m_bComposing || m_candidates.empty()) {
        _HideCandidates();
        return;
    }
    m_candWnd.Show(this, m_candidates, m_sel, m_rcCaret);
}

void CTextService::_HideCandidates() {
    m_candWnd.Hide();
}

void CTextService::_ResetState() {
    m_bComposing = false;
    m_bShiftAlone = false;
    m_input.clear();
    m_candidates.clear();
    m_sel = 0;
}

void CTextService::SelectCandidate(int index) {
    if (!m_bComposing) return;
    _CommitComposition(index, false);
}

STDMETHODIMP CTextService::OnCompositionTerminated(TfEditCookie /*ecWrite*/,
                                                   ITfComposition* pComposition) {
    TipLog("OnCompositionTerminated %p", (void*)pComposition);
    if (m_pComposition == pComposition) {
        m_pComposition->Release();
        m_pComposition = nullptr;
    }
    _ResetState();
    _HideCandidates();
    return S_OK;
}
