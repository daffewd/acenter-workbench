# -*- coding: utf-8 -*-
"""诊断：截主窗 → OCR 收益分析内容区 → 打印 token 几何（定位解析问题）。"""
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'backend'))
os.chdir(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'backend'))
import core.em_grab as g

pids = g._pids()
wins = g._wins(pids)
main = g._real_main(wins)
if not main:
    print('NO MAIN WINDOW'); sys.exit(1)
img = g._shot(main['hwnd'])
if img is None:
    print('SHOT FAIL'); sys.exit(1)
img.save(r'<REPO>/system/finacal/tools/logs/profit_diag.png')
words = g._ocr_tokens(img, box=(0.25, 0.55, 1.0, 1.0))
print('window:', main['w'], 'x', main['h'], '| tokens:', len(words))
KEY = ('收益率', '跑赢', '战胜', '总收益', '清仓', '胜率', '本周', '本月', '今年', '近一年', '至今',
       '收益表现', '收益排名', '股友', '%')
for w in words:
    t = w['text'].replace(' ', '')
    if any(k in t for k in KEY) or t.startswith(('-', '+')):
        print('cy=%5.0f y0=%5.0f cx=%5.0f x0=%5.0f x1=%5.0f | %s' % (
            w['cy'], w['y0'], w['cx'], w['x0'], w['x1'], t))
