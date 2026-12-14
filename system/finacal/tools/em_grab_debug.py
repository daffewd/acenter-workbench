# -*- coding: utf-8 -*-
"""诊断：主窗口截图 + OCR 词 dump（临时调试用）。"""
import ctypes
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'backend'))
import core.em_grab as g  # noqa: E402

pids = g._pids()
print('pids:', pids)
wins = g._wins(pids)
for w in wins[:8]:
    print('  hwnd=0x%X cls=%r title=%r rect=(%d,%d,%d,%d) area=%d' %
          (w['hwnd'], w['cls'], w['title'], w['l'], w['t'], w['w'], w['h'], w['area']))
if not wins:
    print('NO WINDOW')
    sys.exit(1)
main = wins[0]
img = g._shot(main['hwnd'])
if img is None:
    print('SHOT FAIL')
    sys.exit(2)
out = r'C:/Users/<user>\AppData\Local\Temp\_em_grab_debug.png'
img.save(out)
print('saved', out, img.size)
words = g._ocr(img)
h = max((w['y1'] for w in words), default=1)
print('ocr words:', len(words), 'img_h~', h)
for w in words:
    if w['cy'] < h * 0.12:
        print('  TOP y=%.0f..%.0f x=%.0f..%.0f %r' % (w['y0'], w['y1'], w['x0'], w['x1'], w['text']))
# 全部词的前 40 个按 y 排
print('--- first 40 by y ---')
for w in sorted(words, key=lambda x: (x['cy'], x['cx']))[:40]:
    print('  y=%.0f x=%.0f %r' % (w['cy'], w['cx'], w['text']))
