#include "Dictionary.h"

#include <windows.h>
#include <algorithm>
#include <cstring>
#include <fstream>

#pragma pack(push, 1)
struct DictHeader {
    char magic[4];
    uint32_t version;
    uint32_t count;
    uint32_t indexOff;
    uint32_t keyOff;
    uint32_t textOff;
};
struct DictIndex {
    uint32_t keyOff;
    uint16_t keyLen;
    uint16_t textLen;
    uint32_t weight;
    uint32_t textOff;
};
#pragma pack(pop)

namespace {

std::wstring GetUserDataDir() {
    wchar_t buf[MAX_PATH] = {0};
    DWORD n = GetEnvironmentVariableW(L"APPDATA", buf, MAX_PATH);
    if (n == 0 || n >= MAX_PATH) {
        return L".";
    }
    std::wstring dir(buf);
    dir += L"\\JiJianPinyin";
    CreateDirectoryW(dir.c_str(), nullptr);
    return dir;
}

}  // namespace

std::string Dictionary::ToUtf8(const std::wstring& w) {
    if (w.empty()) return std::string();
    int n = WideCharToMultiByte(CP_UTF8, 0, w.c_str(), (int)w.size(), nullptr, 0, nullptr, nullptr);
    std::string s((size_t)n, '\0');
    WideCharToMultiByte(CP_UTF8, 0, w.c_str(), (int)w.size(), &s[0], n, nullptr, nullptr);
    return s;
}

std::wstring Dictionary::FromUtf8(const std::string& s) {
    if (s.empty()) return std::wstring();
    int n = MultiByteToWideChar(CP_UTF8, 0, s.c_str(), (int)s.size(), nullptr, 0);
    std::wstring w((size_t)n, L'\0');
    MultiByteToWideChar(CP_UTF8, 0, s.c_str(), (int)s.size(), &w[0], n);
    return w;
}

bool Dictionary::StartsWith(const std::string& key, const std::string& prefix) {
    return key.size() >= prefix.size() && key.compare(0, prefix.size(), prefix) == 0;
}

bool Dictionary::Load(const std::wstring& binPath) {
    m_loaded = false;
    m_count = 0;
    m_data.clear();

    std::ifstream f(binPath, std::ios::binary | std::ios::ate);
    if (!f) return false;
    std::streamoff size = f.tellg();
    if (size < (std::streamoff)sizeof(DictHeader)) return false;
    f.seekg(0, std::ios::beg);
    m_data.resize((size_t)size);
    if (!f.read(reinterpret_cast<char*>(m_data.data()), size)) return false;
    f.close();

    DictHeader hdr;
    std::memcpy(&hdr, m_data.data(), sizeof(hdr));
    if (std::memcmp(hdr.magic, "PYD1", 4) != 0 || hdr.version != 1) return false;
    if (hdr.indexOff + (uint64_t)hdr.count * sizeof(DictIndex) > m_data.size()) return false;
    if (hdr.keyOff > m_data.size() || hdr.textOff > m_data.size()) return false;

    m_count = hdr.count;
    m_indexOff = hdr.indexOff;
    m_keyOff = hdr.keyOff;
    m_textOff = hdr.textOff;
    m_loaded = true;

    m_userPath = GetUserDataDir() + L"\\user.tsv";
    LoadUser();
    return true;
}

void Dictionary::LoadUser() {
    m_user.clear();
    m_userDirty = false;
    if (m_userPath.empty()) return;

    std::ifstream f(m_userPath, std::ios::binary);
    if (!f) return;
    std::string line;
    while (std::getline(f, line)) {
        if (!line.empty() && line.back() == '\r') line.pop_back();
        if (line.empty()) continue;
        size_t t1 = line.find('\t');
        if (t1 == std::string::npos) continue;
        size_t t2 = line.find('\t', t1 + 1);
        if (t2 == std::string::npos) continue;
        std::string key = line.substr(0, t1);
        uint32_t count = 0;
        try {
            count = (uint32_t)std::stoul(line.substr(t1 + 1, t2 - t1 - 1));
        } catch (...) {
            continue;
        }
        UserEntry e;
        e.text = FromUtf8(line.substr(t2 + 1));
        e.count = count;
        if (!key.empty() && !e.text.empty()) {
            m_user[key].entries.push_back(e);
        }
    }
}

bool Dictionary::SaveUser() {
    if (m_userPath.empty()) return false;
    std::wstring tmp = m_userPath + L".tmp";
    {
        std::ofstream f(tmp, std::ios::binary | std::ios::trunc);
        if (!f) return false;
        for (const auto& kv : m_user) {
            for (const auto& e : kv.second.entries) {
                f << kv.first << '\t' << e.count << '\t' << ToUtf8(e.text) << '\n';
            }
        }
    }
    if (!MoveFileExW(tmp.c_str(), m_userPath.c_str(), MOVEFILE_REPLACE_EXISTING)) {
        DeleteFileW(tmp.c_str());
        return false;
    }
    m_userDirty = false;
    return true;
}

void Dictionary::Learn(const std::wstring& text, const std::string& key) {
    if (text.empty() || key.empty()) return;
    auto& list = m_user[key].entries;
    for (auto& e : list) {
        if (e.text == text) {
            if (e.count < 999999) ++e.count;
            m_userDirty = true;
            return;
        }
    }
    UserEntry e;
    e.text = text;
    e.count = 1;
    list.push_back(e);
    m_userDirty = true;
}

std::vector<Candidate> Dictionary::Query(const std::string& input, size_t limit) {
    std::vector<Candidate> result;
    if (!m_loaded || input.empty()) return result;

    const uint8_t* base = m_data.data();
    auto entryAt = [&](size_t i, DictIndex& out) {
        std::memcpy(&out, base + m_indexOff + i * sizeof(DictIndex), sizeof(DictIndex));
    };
    auto keyView = [&](const DictIndex& e) {
        return std::string(reinterpret_cast<const char*>(base + m_keyOff + e.keyOff), e.keyLen);
    };

    // 找到第一个 key >= input 的条目
    size_t lo = 0, hi = m_count;
    while (lo < hi) {
        size_t mid = (lo + hi) / 2;
        DictIndex e;
        entryAt(mid, e);
        if (keyView(e) < input) {
            lo = mid + 1;
        } else {
            hi = mid;
        }
    }

    std::unordered_map<std::wstring, size_t> seen;
    const size_t kMaxScan = 20000;
    size_t scanned = 0;
    for (size_t i = lo; i < m_count && scanned < kMaxScan; ++i, ++scanned) {
        DictIndex e;
        entryAt(i, e);
        std::string key = keyView(e);
        if (!StartsWith(key, input)) break;

        Candidate c;
        c.key = std::move(key);
        c.text.assign(reinterpret_cast<const wchar_t*>(base + m_textOff + e.textOff), e.textLen);
        c.weight = e.weight;
        c.exact = (c.key.size() == input.size());
        size_t idx = result.size();
        seen[c.text] = idx;
        result.push_back(std::move(c));
    }

    // 合并用户词频
    for (const auto& kv : m_user) {
        if (!StartsWith(kv.first, input)) continue;
        for (const auto& ue : kv.second.entries) {
            auto it = seen.find(ue.text);
            if (it != seen.end()) {
                result[it->second].userCount += ue.count;
            } else {
                Candidate c;
                c.key = kv.first;
                c.text = ue.text;
                c.weight = 0;
                c.userCount = ue.count;
                c.exact = (kv.first.size() == input.size());
                seen[c.text] = result.size();
                result.push_back(std::move(c));
            }
        }
    }

    auto scoreOf = [&](const Candidate& c) -> uint64_t {
        uint64_t s = c.weight;
        if (c.exact) s += 3000000ULL;
        s += (uint64_t)std::min<uint32_t>(c.userCount, 1000u) * 100000ULL;
        uint32_t extra = (uint32_t)(c.key.size() - input.size());
        s += extra < 200 ? (200 - extra) : 0;
        return s;
    };
    std::stable_sort(result.begin(), result.end(), [&](const Candidate& a, const Candidate& b) {
        uint64_t sa = scoreOf(a), sb = scoreOf(b);
        if (sa != sb) return sa > sb;
        if (a.exact != b.exact) return a.exact;
        return a.text.size() < b.text.size();
    });

    if (result.size() > limit) result.resize(limit);
    return result;
}
