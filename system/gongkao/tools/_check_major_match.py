# -*- coding: utf-8 -*-
"""专业匹配回归测试（权威目录接入后）。

覆盖三类case：
  A. 修复前会误判的（法学 ⊂ 书法学）
  B. 必须保持正常的（会计 → 会计学、工学门类、研究生学科兜底）
  C. 用户真实画像 + 北京岗4/岗5

用法：python system/gongkao/tools/_check_major_match.py
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", "..", ".."))
sys.path.insert(0, HERE)

import match_positions as M  # noqa: E402

ok_all = True


def check(label, got, want):
    global ok_all
    good = got == want
    ok_all = ok_all and good
    print(("  ✓ " if good else "  ✗ ") + label + ("" if good else "  got=%r want=%r" % (got, want)))


def prof(majors, codes=None, edu="本科", deg="学士"):
    return M.normalize_profile({"education": edu, "degree": deg,
                                "major_names": majors, "major_codes": codes or [],
                                "political": "群众"})


print("A. 子串误伤（修复前「法学」会归到美术学类）")
p = prof(["法学"], ["0301"])
uc = M.resolve_classes(p)
cats = M.resolve_user_categories(p, uc)
print("   命中类:", list(uc), "| 门类:", cats)
check("法学 → 法学类", "法学类" in uc, True)
check("法学 → 不再命中美术学类", "美术学类" in uc, False)
check("法学 门类 = 03", "03" in cats, True)
check("法学 → 艺术学门类 13 不存在", "13" in cats, False)
check("「书法学（130405T）」不判符合法学", M.major_allowed(p, "本科：书法学（130405T）", uc, cats)[0], False)
check("「法学类（0301）」判符合", M.major_allowed(p, "本科：法学类（0301）", uc, cats)[0], True)
check("「艺术学（13）」不判符合", M.major_allowed(p, "本科：艺术学（13）", uc, cats)[0], False)
# 职位串的正常写法（专业名前后都是汉字）不能漏
check("「普通高等学校法学专业」判符合",
      M.major_allowed(p, "普通高等学校法学专业、知识产权专业；普通高等学校法学一级学科", uc, cats)[0], True)
check("「民商法学（030105）」判符合（法学门类下二级学科）",
      M.major_allowed(p, "研究生：宪法学与行政法学（030103），民商法学（030105）", uc, cats)[0], True)

print("\nA2. 反向：书法学考生不该命中法学岗")
p2 = prof(["书法学"], ["1304"])
uc2 = M.resolve_classes(p2)
c2 = M.resolve_user_categories(p2, uc2)
print("   命中类:", list(uc2), "| 门类:", c2)
check("书法学 → 美术学类", "美术学类" in uc2, True)
check("书法学 → 不命中法学类", "法学类" in uc2, False)
check("「法学类（0301）」不判符合", M.major_allowed(p2, "本科：法学类（0301）", uc2, c2)[0], False)

print("\nB. 正常路径不能被改坏")
# 简写补全：会计 → 会计学（精确查不到「会计」，走子串）
p3 = prof(["会计"])
uc3 = M.resolve_classes(p3)
check("会计（简写）仍能归到会计学类/工商管理类",
      bool({"会计学类", "工商管理类", "财会审计类"} & set(uc3)), True)

# 心理学 vs 应用心理学
p4 = prof(["应用心理学"], ["0711"])
uc4 = M.resolve_classes(p4)
check("应用心理学 → 心理学类", "心理学类" in uc4, True)
check("应用心理学 门类 = 07 理学", "07" in M.resolve_user_categories(p4, uc4), True)

# 岗位写「心理学类」应能命中
check("「心理学类（0711）」判符合", M.major_allowed(p4, "本科：心理学类（0711）", uc4)[0], True)
# 但岗位写「应用心理学」时，普通「心理学」考生不该被判中（尾部撞车）
p5 = prof(["心理学"], ["0711"])
uc5 = M.resolve_classes(p5)
check("「应用心理学（071102）」不因尾部撞车判符合",
      M.major_allowed(p5, "研究生：应用心理学（071102）", uc5)[0], False)

print("\nC. 用户真实画像（工学硕士·信息与通信工程 0810）")
pf = json.load(open(os.path.join(ROOT, "data", "gongkao", "profile.json"), encoding="utf-8"))
pp = M.normalize_profile(pf)
ucp = M.resolve_classes(pp)
cp = M.resolve_user_categories(pp, ucp)
print("   命中类:", list(ucp), "| 门类:", cp)
check("含工学门类 08", "08" in cp, True)
check("研究生学科精确命中（grad）", M.major_index()["grad"].get("信息与通信工程", {}).get("code"), "0810")
check("研究生学科不再只靠子串（命中项含「信息与通信工程」）", "信息与通信工程" in ucp, True)
check("本科类兜底仍在（电子信息类）", "电子信息类" in ucp, True)

jobs = {}
for ln in open(os.path.join(ROOT, "data", "gongkao", "provinces", "bj.jsonl"), encoding="utf-8"):
    j = json.loads(ln)
    if j.get("position_name") in ("综合执法岗4", "综合执法岗5"):
        jobs[j["position_name"]] = j
r5 = M.major_allowed(pp, jobs["综合执法岗5"]["major"], ucp, cp)
r4 = M.major_allowed(pp, jobs["综合执法岗4"]["major"], ucp, cp)
print("   岗5:", r5, "\n   岗4:", r4)
check("岗5（理学07/工学08）符合", r5[0], True)
check("岗4（法学类/公共管理类）不符合", r4[0], False)

print("\n" + ("RESULT: PASS" if ok_all else "RESULT: FAIL"))
sys.exit(0 if ok_all else 1)
