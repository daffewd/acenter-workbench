#pragma once
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif

#include <windows.h>
#include <msctf.h>

#include <functional>
#include <string>
#include <vector>

#include "Dictionary.h"

extern HINSTANCE g_hInstance;
extern LONG g_cObjects;
extern LONG g_cLocks;

extern const CLSID CLSID_JiJianPinyin;
extern const GUID GUID_JiJianPinyin_Profile;
extern const GUID GUID_JiJianPinyin_DisplayAttr;
extern const GUID GUID_JiJianPinyin_LangBarItem;

#define IME_NAME L"极简拼音"
#define IME_CLSID_STR L"{9C2F9E2A-6C3B-4F57-9E3A-3C7D1B2A5E01}"
#define IME_PROFILE_STR L"{6E3D2A44-8B41-4C7E-A1F2-5D9B0C3E7A12}"
#define IME_LANGID 0x0804
#define IME_PAGE_SIZE 9

std::wstring Utf8ToWide(const std::string& s);
std::string WideToUtf8(const std::wstring& s);
std::wstring GetModuleDir();
void TipLog(const char* fmt, ...);

class CTextService;

class CandidateWindow {
public:
    CandidateWindow();
    ~CandidateWindow();

    bool Create();
    void Destroy();

    void Show(CTextService* owner, const std::vector<Candidate>& items, int selIndex, const RECT& caret);
    void Hide();
    bool IsVisible() const { return m_bVisible; }

    LRESULT HandleMessage(HWND hwnd, UINT msg, WPARAM wp, LPARAM lp);

private:
    void Paint(HWND hwnd);
    int HitTest(int x, int y) const;
    void ApplyFont(int dpi);
    void ReleaseFont();

    HWND m_hwnd = nullptr;
    CTextService* m_owner = nullptr;
    HFONT m_font = nullptr;
    std::vector<std::wstring> m_display;
    int m_pageStart = 0;
    int m_selLocal = 0;
    int m_pageIndex = 0;
    int m_pageCount = 1;
    int m_width = 0;
    int m_height = 0;
    int m_dpi = 96;
    bool m_bVisible = false;
    RECT m_itemRects[IME_PAGE_SIZE] = {};
};

class CTextService : public ITfTextInputProcessorEx,
                     public ITfThreadMgrEventSink,
                     public ITfThreadFocusSink,
                     public ITfKeyEventSink,
                     public ITfCompositionSink,
                     public ITfCompartmentEventSink,
                     public ITfLangBarItemButton,
                     public ITfLangBarItemSink,
                     public ITfDisplayAttributeProvider {
public:
    CTextService();
    ~CTextService();

    // IUnknown
    STDMETHODIMP QueryInterface(REFIID riid, void** ppv) override;
    STDMETHODIMP_(ULONG) AddRef() override;
    STDMETHODIMP_(ULONG) Release() override;

    // ITfTextInputProcessor / ITfTextInputProcessorEx
    STDMETHODIMP Activate(ITfThreadMgr* ptim, TfClientId tid) override;
    STDMETHODIMP Deactivate() override;
    STDMETHODIMP ActivateEx(ITfThreadMgr* ptim, TfClientId tid, DWORD dwFlags) override;

    // ITfThreadMgrEventSink
    STDMETHODIMP OnInitDocumentMgr(ITfDocumentMgr* pdim) override;
    STDMETHODIMP OnUninitDocumentMgr(ITfDocumentMgr* pdim) override;
    STDMETHODIMP OnSetFocus(ITfDocumentMgr* pdimFocus, ITfDocumentMgr* pdimPrevFocus) override;
    STDMETHODIMP OnPushContext(ITfContext* pic) override;
    STDMETHODIMP OnPopContext(ITfContext* pic) override;

    // ITfThreadFocusSink
    STDMETHODIMP OnSetThreadFocus() override;
    STDMETHODIMP OnKillThreadFocus() override;

    // ITfKeyEventSink
    STDMETHODIMP OnSetFocus(BOOL fForeground) override;
    STDMETHODIMP OnTestKeyDown(ITfContext* pic, WPARAM wParam, LPARAM lParam, BOOL* pfEaten) override;
    STDMETHODIMP OnKeyDown(ITfContext* pic, WPARAM wParam, LPARAM lParam, BOOL* pfEaten) override;
    STDMETHODIMP OnTestKeyUp(ITfContext* pic, WPARAM wParam, LPARAM lParam, BOOL* pfEaten) override;
    STDMETHODIMP OnKeyUp(ITfContext* pic, WPARAM wParam, LPARAM lParam, BOOL* pfEaten) override;
    STDMETHODIMP OnPreservedKey(ITfContext* pic, REFGUID rguid, BOOL* pfEaten) override;

    // ITfCompositionSink
    STDMETHODIMP OnCompositionTerminated(TfEditCookie ecWrite, ITfComposition* pComposition) override;

    // ITfCompartmentEventSink
    STDMETHODIMP OnChange(REFGUID rguid) override;

    // ITfLangBarItem
    STDMETHODIMP GetInfo(TF_LANGBARITEMINFO* pInfo) override;
    STDMETHODIMP GetStatus(DWORD* pdwStatus) override;
    STDMETHODIMP Show(BOOL fShow) override;
    STDMETHODIMP GetTooltipString(BSTR* pbstrToolTip) override;

    // ITfLangBarItemButton
    STDMETHODIMP OnClick(TfLBIClick click, POINT pt, const RECT* prcArea) override;
    STDMETHODIMP InitMenu(ITfMenu* pMenu) override;
    STDMETHODIMP OnMenuSelect(UINT wID) override;
    STDMETHODIMP GetIcon(HICON* phIcon) override;
    STDMETHODIMP GetText(BSTR* pbstrText) override;

    // ITfLangBarItemSink
    STDMETHODIMP OnUpdate(DWORD dwFlags) override;

    // ITfDisplayAttributeProvider
    STDMETHODIMP EnumDisplayAttributeInfo(IEnumTfDisplayAttributeInfo** ppEnum) override;
    STDMETHODIMP GetDisplayAttributeInfo(REFGUID guid, ITfDisplayAttributeInfo** ppInfo) override;

    void SelectCandidate(int index);
    void ToggleChinese();

private:
    bool _HasContext() const { return m_pContext != nullptr; }
    bool _EnsureContext(ITfContext* pic);
    bool _ShouldEatKey(WPARAM vk) const;
    bool _HandleComposingKey(WPARAM vk, LPARAM lParam);
    void _HandlePunctuation(WPARAM vk);
    void _StartComposition(char ch);
    void _UpdateComposition();
    void _CommitComposition(int index, bool raw);
    void _CancelComposition();
    void _CommitText(const std::wstring& text);
    void _RefreshCandidates();
    void _MoveSelection(int delta);
    bool _ChangePage(int step);
    void _ShowCandidates();
    void _HideCandidates();
    void _ResetState();
    void _UpdateCaretRect(TfEditCookie ec, ITfRange* range);
    void _SetDisplayAttribute(TfEditCookie ec, ITfRange* range);
    HRESULT _RequestSession(const std::function<HRESULT(TfEditCookie)>& fn);

    void _InitCompartment();
    void _ReleaseCompartment();
    void _ApplyChineseMode(bool chinese);
    void _SyncChineseMode();
    void _WriteCompartment(bool chinese);
    void _AdviseLangBarItem();
    void _UnadviseLangBarItem();
    void _RefreshLangBarItem();

    LONG m_cRef = 1;
    ITfThreadMgr* m_pThreadMgr = nullptr;
    TfClientId m_tid = 0;
    ITfContext* m_pContext = nullptr;
    ITfComposition* m_pComposition = nullptr;
    DWORD m_dwThreadMgrCookie = TF_INVALID_COOKIE;
    DWORD m_dwThreadFocusCookie = TF_INVALID_COOKIE;
    bool m_bKeySinkAdvised = false;

    ITfLangBarItemMgr* m_pLangBarMgr = nullptr;
    DWORD m_dwLangBarCookie = TF_INVALID_COOKIE;

    ITfCompartment* m_pCompartment = nullptr;
    DWORD m_dwCompartmentCookie = TF_INVALID_COOKIE;
    bool m_bUpdatingCompartment = false;

    bool m_bChinese = true;
    bool m_bComposing = false;
    bool m_bShiftAlone = false;
    TfGuidAtom m_gaDisplayAttr = TF_INVALID_GUIDATOM;
    std::string m_input;
    std::vector<Candidate> m_candidates;
    int m_sel = 0;
    RECT m_rcCaret = {};
    CandidateWindow m_candWnd;
    Dictionary m_dict;
};
