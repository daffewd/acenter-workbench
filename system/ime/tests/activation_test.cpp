// 注册与激活自检：通过 TSF 官方的语言配置接口激活「极简拼音」。
#include <windows.h>
#include <msctf.h>
#include <cstdio>

static const CLSID kClsid = {
    0x9c2f9e2a, 0x6c3b, 0x4f57, {0x9e, 0x3a, 0x3c, 0x7d, 0x1b, 0x2a, 0x5e, 0x01}};
static const GUID kProfile = {
    0x6e3d2a44, 0x8b41, 0x4c7e, {0xa1, 0xf2, 0x5d, 0x9b, 0x0c, 0x3e, 0x7a, 0x12}};

typedef HRESULT(WINAPI* PFN_CreateThreadMgr)(ITfThreadMgr**);
typedef HRESULT(WINAPI* PFN_DestroyThreadMgr)(ITfThreadMgr*);

static bool FindProfile(ITfInputProcessorProfiles* profiles, bool* active) {
    IEnumTfLanguageProfiles* en = nullptr;
    if (FAILED(profiles->EnumLanguageProfiles(0x0804, &en)) || !en) return false;
    bool found = false;
    TF_LANGUAGEPROFILE lp = {};
    ULONG fetched = 0;
    while (en->Next(1, &lp, &fetched) == S_OK && fetched == 1) {
        if (IsEqualCLSID(lp.clsid, kClsid) && IsEqualGUID(lp.guidProfile, kProfile)) {
            found = true;
            if (active) *active = lp.fActive != FALSE;
        }
    }
    en->Release();
    return found;
}

int wmain() {
    HRESULT hr = CoInitializeEx(nullptr, COINIT_APARTMENTTHREADED);
    if (FAILED(hr)) {
        wprintf(L"FAIL: CoInitializeEx 0x%08X\n", (unsigned)hr);
        return 1;
    }
    MSG msg;
    PeekMessage(&msg, nullptr, WM_USER, WM_USER, PM_NOREMOVE);

    HMODULE msctf = LoadLibraryW(L"msctf.dll");
    auto create = reinterpret_cast<PFN_CreateThreadMgr>(GetProcAddress(msctf, "TF_CreateThreadMgr"));
    auto destroy = reinterpret_cast<PFN_DestroyThreadMgr>(GetProcAddress(msctf, "TF_DestroyThreadMgr"));
    if (!create) {
        wprintf(L"FAIL: TF_CreateThreadMgr not found\n");
        return 1;
    }

    ITfThreadMgr* tm = nullptr;
    hr = create(&tm);
    if (FAILED(hr) || !tm) {
        wprintf(L"FAIL: TF_CreateThreadMgr 0x%08X\n", (unsigned)hr);
        return 1;
    }
    TfClientId tid = 0;
    tm->Activate(&tid);

    ITfInputProcessorProfiles* profiles = nullptr;
    hr = CoCreateInstance(CLSID_TF_InputProcessorProfiles, nullptr, CLSCTX_INPROC_SERVER,
                          IID_ITfInputProcessorProfiles, (void**)&profiles);
    if (FAILED(hr) || !profiles) {
        wprintf(L"FAIL: ITfInputProcessorProfiles 0x%08X\n", (unsigned)hr);
        if (destroy) destroy(tm); else tm->Release();
        return 1;
    }

    bool active = false;
    bool found = FindProfile(profiles, &active);
    wprintf(L"profile registered: %s (active=%d)\n", found ? L"YES" : L"NO", active ? 1 : 0);
    if (!found) {
        wprintf(L"FAIL: 未找到「极简拼音」语言配置，请先以管理员运行 install.ps1\n");
        profiles->Release();
        if (destroy) destroy(tm); else tm->Release();
        return 1;
    }

    hr = profiles->ActivateLanguageProfile(kClsid, 0x0804, kProfile);
    wprintf(L"ActivateLanguageProfile -> 0x%08X\n", (unsigned)hr);

    // 激活是异步的，最多等待 2 秒
    bool activated = false;
    for (int i = 0; i < 20; ++i) {
        while (PeekMessage(&msg, nullptr, 0, 0, PM_REMOVE)) {
            TranslateMessage(&msg);
            DispatchMessage(&msg);
        }
        Sleep(100);
        active = false;
        if (FindProfile(profiles, &active) && active) {
            activated = true;
            break;
        }
    }
    wprintf(L"profile active: %s\n", activated ? L"YES" : L"NO");

    profiles->Release();
    tm->Deactivate();
    if (destroy) destroy(tm); else tm->Release();
    CoUninitialize();

    if (SUCCEEDED(hr) && activated) {
        wprintf(L"TIP REGISTRATION TEST PASSED\n");
        return 0;
    }
    wprintf(L"TIP REGISTRATION TEST FAILED\n");
    return 1;
}
