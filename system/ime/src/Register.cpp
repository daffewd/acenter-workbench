#include "ime.h"

#include <string>

namespace {

const wchar_t kCatKeyboard[] = L"{34745C63-B2F0-4784-8B67-5E12C8701A31}";
const wchar_t kCatImmersive[] = L"{13A016DF-560B-46CD-947A-4C3AF1E0E35D}";

LONG SetString(HKEY key, LPCWSTR name, LPCWSTR value) {
    return RegSetValueExW(key, name, 0, REG_SZ, reinterpret_cast<const BYTE*>(value),
                          (DWORD)((wcslen(value) + 1) * sizeof(wchar_t)));
}

LONG SetDword(HKEY key, LPCWSTR name, DWORD value) {
    return RegSetValueExW(key, name, 0, REG_DWORD, reinterpret_cast<const BYTE*>(&value),
                          sizeof(value));
}

bool CreateKey(HKEY root, const std::wstring& path, HKEY* out) {
    return RegCreateKeyExW(root, path.c_str(), 0, nullptr, 0, KEY_WRITE, nullptr, out, nullptr) ==
           ERROR_SUCCESS;
}

void CreateEmptyKey(HKEY root, const std::wstring& path) {
    HKEY key = nullptr;
    if (CreateKey(root, path, &key)) {
        RegCloseKey(key);
    }
}

void WriteProfileRegistry() {
    const std::wstring base = std::wstring(L"SOFTWARE\\Microsoft\\CTF\\TIP\\") + IME_CLSID_STR;
    const std::wstring profile =
        base + L"\\LanguageProfile\\0x00000804\\" + IME_PROFILE_STR;

    HKEY key = nullptr;
    if (CreateKey(HKEY_LOCAL_MACHINE, profile, &key)) {
        SetString(key, L"Description", IME_NAME);
        SetDword(key, L"Enable", 1);
        RegCloseKey(key);
    }

    CreateEmptyKey(HKEY_LOCAL_MACHINE,
                   base + L"\\Category\\Category\\" + kCatKeyboard + L"\\" + IME_CLSID_STR);
    CreateEmptyKey(HKEY_LOCAL_MACHINE,
                   base + L"\\Category\\Category\\" + kCatImmersive + L"\\" + IME_CLSID_STR);
    CreateEmptyKey(HKEY_LOCAL_MACHINE,
                   base + L"\\Category\\Item\\" + IME_CLSID_STR + L"\\" + kCatKeyboard);
    CreateEmptyKey(HKEY_LOCAL_MACHINE,
                   base + L"\\Category\\Item\\" + IME_CLSID_STR + L"\\" + kCatImmersive);
}

#ifdef _WIN64
void RegisterTsf() {
    HRESULT hrCom = CoInitializeEx(nullptr, COINIT_APARTMENTTHREADED);

    ITfInputProcessorProfiles* profiles = nullptr;
    if (SUCCEEDED(CoCreateInstance(CLSID_TF_InputProcessorProfiles, nullptr, CLSCTX_INPROC_SERVER,
                                   IID_ITfInputProcessorProfiles, (void**)&profiles))) {
        profiles->AddLanguageProfile(CLSID_JiJianPinyin, 0x0804, GUID_JiJianPinyin_Profile, IME_NAME,
                                     (ULONG)wcslen(IME_NAME), L"", 0, 0);
        profiles->EnableLanguageProfile(CLSID_JiJianPinyin, 0x0804, GUID_JiJianPinyin_Profile, TRUE);
        profiles->Release();
    }

    ITfCategoryMgr* category = nullptr;
    if (SUCCEEDED(CoCreateInstance(CLSID_TF_CategoryMgr, nullptr, CLSCTX_INPROC_SERVER,
                                   IID_ITfCategoryMgr, (void**)&category))) {
        TfGuidAtom atom = 0;
        category->RegisterGUID(GUID_JiJianPinyin_DisplayAttr, &atom);
        category->RegisterCategory(CLSID_JiJianPinyin, GUID_TFCAT_TIP_KEYBOARD, CLSID_JiJianPinyin);
        category->RegisterCategory(CLSID_JiJianPinyin, GUID_TFCAT_TIPCAP_IMMERSIVESUPPORT,
                                   CLSID_JiJianPinyin);
        category->RegisterCategory(CLSID_JiJianPinyin, GUID_TFCAT_DISPLAYATTRIBUTEPROVIDER,
                                   CLSID_JiJianPinyin);
        category->Release();
    }

    if (SUCCEEDED(hrCom)) {
        CoUninitialize();
    }
}

void UnregisterTsf() {
    HRESULT hrCom = CoInitializeEx(nullptr, COINIT_APARTMENTTHREADED);

    ITfInputProcessorProfiles* profiles = nullptr;
    if (SUCCEEDED(CoCreateInstance(CLSID_TF_InputProcessorProfiles, nullptr, CLSCTX_INPROC_SERVER,
                                   IID_ITfInputProcessorProfiles, (void**)&profiles))) {
        profiles->RemoveLanguageProfile(CLSID_JiJianPinyin, 0x0804, GUID_JiJianPinyin_Profile);
        profiles->Release();
    }

    ITfCategoryMgr* category = nullptr;
    if (SUCCEEDED(CoCreateInstance(CLSID_TF_CategoryMgr, nullptr, CLSCTX_INPROC_SERVER,
                                   IID_ITfCategoryMgr, (void**)&category))) {
        category->UnregisterCategory(CLSID_JiJianPinyin, GUID_TFCAT_TIP_KEYBOARD,
                                     CLSID_JiJianPinyin);
        category->UnregisterCategory(CLSID_JiJianPinyin, GUID_TFCAT_TIPCAP_IMMERSIVESUPPORT,
                                     CLSID_JiJianPinyin);
        category->UnregisterCategory(CLSID_JiJianPinyin, GUID_TFCAT_DISPLAYATTRIBUTEPROVIDER,
                                     CLSID_JiJianPinyin);
        category->Release();
    }

    if (SUCCEEDED(hrCom)) {
        CoUninitialize();
    }

    std::wstring base = std::wstring(L"SOFTWARE\\Microsoft\\CTF\\TIP\\") + IME_CLSID_STR;
    RegDeleteTreeW(HKEY_LOCAL_MACHINE, base.c_str());
}
#endif

}  // namespace

STDAPI DllRegisterServer(void) {
    wchar_t modulePath[MAX_PATH] = {0};
    if (GetModuleFileNameW(g_hInstance, modulePath, MAX_PATH) == 0) {
        return E_FAIL;
    }

    HKEY clsid = nullptr;
    if (!CreateKey(HKEY_CLASSES_ROOT, std::wstring(L"CLSID\\") + IME_CLSID_STR, &clsid)) {
        return E_FAIL;
    }
    SetString(clsid, nullptr, IME_NAME);

    HKEY inproc = nullptr;
    if (CreateKey(clsid, L"InprocServer32", &inproc)) {
        SetString(inproc, nullptr, modulePath);
        SetString(inproc, L"ThreadingModel", L"Apartment");
        RegCloseKey(inproc);
    }
    RegCloseKey(clsid);

#ifdef _WIN64
    RegisterTsf();
    WriteProfileRegistry();
#endif

    return S_OK;
}

STDAPI DllUnregisterServer(void) {
#ifdef _WIN64
    UnregisterTsf();
#endif
    RegDeleteTreeW(HKEY_CLASSES_ROOT, (std::wstring(L"CLSID\\") + IME_CLSID_STR).c_str());
    return S_OK;
}
