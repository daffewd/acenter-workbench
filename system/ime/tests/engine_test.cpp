#include "Dictionary.h"

#include <cstdio>
#include <string>
#include <vector>

static int g_fail = 0;

static void PrintTop(const std::vector<Candidate>& v, size_t n) {
    for (size_t i = 0; i < v.size() && i < n; ++i) {
        wprintf(L"    %zu) %ls  [key=%hs w=%u user=%u exact=%d]\n", i + 1, v[i].text.c_str(),
                v[i].key.c_str(), v[i].weight, v[i].userCount, v[i].exact ? 1 : 0);
    }
}

static bool ExpectInTop(const std::vector<Candidate>& v, const wchar_t* word, size_t n) {
    for (size_t i = 0; i < v.size() && i < n; ++i) {
        if (v[i].text == word) return true;
    }
    wprintf(L"  FAIL: \"%ls\" not in top %zu\n", word, n);
    g_fail++;
    return false;
}

int wmain(int argc, wchar_t** argv) {
    std::wstring path = argc > 1 ? argv[1] : L"dict\\dict.bin";
    Dictionary dict;
    if (!dict.Load(path)) {
        wprintf(L"FAIL: cannot load %ls\n", path.c_str());
        return 2;
    }
    wprintf(L"Loaded dictionary: %ls\n", path.c_str());

    struct Case { const char* input; const wchar_t* expect; };
    const Case cases[] = {
        {"nihao", L"你好"},
        {"beijing", L"北京"},
        {"zhongguo", L"中国"},
        {"women", L"我们"},
        {"shurufa", L"输入法"},
    };
    for (const auto& c : cases) {
        auto v = dict.Query(c.input, 20);
        wprintf(L"[query] %hs -> %zu candidates\n", c.input, v.size());
        PrintTop(v, 5);
        ExpectInTop(v, c.expect, 5);
    }

    auto prefix = dict.Query("wom", 10);
    wprintf(L"[prefix] wom -> %zu candidates\n", prefix.size());
    PrintTop(prefix, 5);
    ExpectInTop(prefix, L"我们", 5);

    auto empty = dict.Query("", 10);
    if (!empty.empty()) {
        wprintf(L"FAIL: empty input returned %zu candidates\n", empty.size());
        g_fail++;
    }

    // 用户学习：把靠后的候选学习到首位
    auto before = dict.Query("nihao", 20);
    if (before.size() >= 3) {
        std::wstring word = before[2].text;
        for (int i = 0; i < 50; ++i) dict.Learn(word, "nihao");
        dict.SaveUser();
        auto after = dict.Query("nihao", 20);
        if (after.empty() || after[0].text != word) {
            wprintf(L"FAIL: learned word did not rank first\n");
            g_fail++;
        } else {
            wprintf(L"[learn] %ls promoted to first\n", word.c_str());
        }
    }

    if (g_fail == 0) {
        wprintf(L"ALL TESTS PASSED\n");
        return 0;
    }
    wprintf(L"%d TEST(S) FAILED\n", g_fail);
    return 1;
}
