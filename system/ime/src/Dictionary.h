#pragma once
#include <string>
#include <vector>
#include <cstdint>
#include <unordered_map>

struct Candidate {
    std::wstring text;
    std::string key;
    uint32_t weight = 0;
    uint32_t userCount = 0;
    bool exact = false;
};

// 本地拼音词典：加载 dict.bin，二分前缀检索，合并用户词频。
class Dictionary {
public:
    bool Load(const std::wstring& binPath);
    void LoadUser();
    bool SaveUser();
    bool IsLoaded() const { return m_loaded; }

    std::vector<Candidate> Query(const std::string& input, size_t limit);
    void Learn(const std::wstring& text, const std::string& key);

private:
    struct UserEntry {
        std::wstring text;
        uint32_t count = 0;
    };
    struct UserWord {
        std::vector<UserEntry> entries;
    };

    static std::string ToUtf8(const std::wstring& w);
    static std::wstring FromUtf8(const std::string& s);
    static bool StartsWith(const std::string& key, const std::string& prefix);

    std::vector<uint8_t> m_data;
    bool m_loaded = false;
    uint32_t m_count = 0;
    uint32_t m_indexOff = 0;
    uint32_t m_keyOff = 0;
    uint32_t m_textOff = 0;

    std::wstring m_userPath;
    std::unordered_map<std::string, UserWord> m_user;
    bool m_userDirty = false;
};
