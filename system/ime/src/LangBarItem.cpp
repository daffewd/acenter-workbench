#include "ime.h"

namespace {

const wchar_t kItemDesc[] = L"极简拼音";

}  // namespace

void CTextService::_AdviseLangBarItem() {
    if (m_dwLangBarCookie != TF_INVALID_COOKIE) return;
    if (!m_pThreadMgr) return;
    if (FAILED(m_pThreadMgr->QueryInterface(IID_ITfLangBarItemMgr, (void**)&m_pLangBarMgr)) ||
        !m_pLangBarMgr) {
        return;
    }
    if (FAILED(m_pLangBarMgr->AddItem(static_cast<ITfLangBarItemButton*>(this)))) {
        TipLog("LangBar AddItem failed");
        m_pLangBarMgr->Release();
        m_pLangBarMgr = nullptr;
        return;
    }
    if (FAILED(m_pLangBarMgr->AdviseItemSink(static_cast<ITfLangBarItemSink*>(this),
                                             &m_dwLangBarCookie, GUID_JiJianPinyin_LangBarItem))) {
        m_dwLangBarCookie = TF_INVALID_COOKIE;
        TipLog("LangBar AdviseItemSink failed");
    }
}

void CTextService::_UnadviseLangBarItem() {
    if (m_pLangBarMgr) {
        if (m_dwLangBarCookie != TF_INVALID_COOKIE) {
            m_pLangBarMgr->UnadviseItemSink(m_dwLangBarCookie);
            m_dwLangBarCookie = TF_INVALID_COOKIE;
        }
        m_pLangBarMgr->RemoveItem(static_cast<ITfLangBarItemButton*>(this));
        m_pLangBarMgr->Release();
        m_pLangBarMgr = nullptr;
    }
}

void CTextService::_RefreshLangBarItem() {
    // 语言栏会在输入模式 compartment 变化时重新查询 GetText，这里无需主动刷新。
}

STDMETHODIMP CTextService::GetInfo(TF_LANGBARITEMINFO* pInfo) {
    if (!pInfo) return E_INVALIDARG;
    pInfo->clsidService = CLSID_JiJianPinyin;
    pInfo->guidItem = GUID_JiJianPinyin_LangBarItem;
    pInfo->dwStyle = TF_LBI_STYLE_BTN_BUTTON | TF_LBI_STYLE_SHOWNINTRAY;
    pInfo->ulSort = 0;
    lstrcpynW(pInfo->szDescription, kItemDesc, ARRAYSIZE(pInfo->szDescription));
    return S_OK;
}

STDMETHODIMP CTextService::GetStatus(DWORD* pdwStatus) {
    if (!pdwStatus) return E_INVALIDARG;
    *pdwStatus = 0;
    return S_OK;
}

STDMETHODIMP CTextService::Show(BOOL /*fShow*/) { return S_OK; }

STDMETHODIMP CTextService::GetTooltipString(BSTR* pbstrToolTip) {
    if (!pbstrToolTip) return E_INVALIDARG;
    *pbstrToolTip = SysAllocString(m_bChinese ? L"极简拼音 - 中文" : L"极简拼音 - 英文");
    return *pbstrToolTip ? S_OK : E_OUTOFMEMORY;
}

STDMETHODIMP CTextService::GetText(BSTR* pbstrText) {
    if (!pbstrText) return E_INVALIDARG;
    *pbstrText = SysAllocString(m_bChinese ? L"中" : L"英");
    return *pbstrText ? S_OK : E_OUTOFMEMORY;
}

STDMETHODIMP CTextService::GetIcon(HICON* /*phIcon*/) { return E_NOTIMPL; }

STDMETHODIMP CTextService::OnClick(TfLBIClick click, POINT /*pt*/, const RECT* /*prcArea*/) {
    if (click == TF_LBI_CLK_LEFT) {
        ToggleChinese();
    }
    return S_OK;
}

STDMETHODIMP CTextService::InitMenu(ITfMenu* /*pMenu*/) { return S_OK; }

STDMETHODIMP CTextService::OnMenuSelect(UINT /*wID*/) { return S_OK; }

STDMETHODIMP CTextService::OnUpdate(DWORD /*dwFlags*/) { return S_OK; }
