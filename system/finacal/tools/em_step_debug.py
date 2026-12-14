# -*- coding: utf-8 -*-
"""分步重放交易面板打开流程，每步打印状态（临时调试）。"""
import sys
import time

sys.path.insert(0, r'<REPO>\system\finacal\backend')
import core.em_grab as g  # noqa: E402


def dump_wins(tag):
    wins = g._wins(g._pids())
    print('[%s] windows:' % tag)
    for w in wins[:6]:
        print('   0x%X %r %r (%d,%d,%d,%d) area=%d' % (w['hwnd'], w['cls'][:24], w['title'][:20], w['l'], w['t'], w['w'], w['h'], w['area']))
    return wins


def words_in(img, y0r, y1r, tag):
    words = g._ocr(img)
    h = max((w['y1'] for w in words), default=1)
    sel = [w for w in words if y0r * h <= w['cy'] <= y1r * h]
    print('[%s] %d words in band %.2f-%.2f:' % (tag, len(sel), y0r, y1r))
    for w in sorted(sel, key=lambda x: (x['cy'], x['cx']))[:30]:
        print('   y=%.0f x=%.0f %r' % (w['cy'], w['cx'], w['text']))
    return words


pids = g._pids()
wins = g._wins(pids)
main = g._real_main(wins) or wins[0]
print('main:', main['hwnd'], main['title'], main['w'], main['h'])
g._foreground(main['hwnd'])

# step1: 顶栏 OCR 找「交易」
img = g._shot(main['hwnd'])
words = words_in(img, 0.0, 0.06, 'top')
menu = g._find(words, r'交易', band=(0.0, 0.06))
print('menu match:', menu and (menu['text'], round(menu['cx']), round(menu['cy'])))
if not menu:
    sys.exit('no menu')

# step2: 点击菜单 → 等下拉
g._click_win(main, menu['cx'], menu['cy'])
time.sleep(1.5)
wins2 = dump_wins('after-menu-click')
cands = [w for w in wins2 if w['hwnd'] != main['hwnd'] and w['w'] < 600]
print('dropdown candidates:', len(cands))
if not cands:
    img2 = g._shot(main['hwnd'])
    img2.save(r'C:/Users/<user>\AppData\Local\Temp\_em_step2.png')
    sys.exit('no dropdown window')

# step3: 下拉 OCR
dd = cands[0]
img3 = g._shot(dd['hwnd'])
img3.save(r'C:/Users/<user>\AppData\Local\Temp\_em_dropdown.png')
w3 = g._ocr(img3)
print('[dropdown] %d words:' % len(w3))
for w in sorted(w3, key=lambda x: (x['cy'], x['cx']))[:25]:
    print('   y=%.0f x=%.0f %r' % (w['cy'], w['cx'], w['text']))
item = g._find(w3, r'东方财富证券')
print('item match:', item and (item['text'], round(item['cx']), round(item['cy'])))
if not item:
    sys.exit('no item')

# step4: 点击下拉项 → 等面板/登录框
g._click_win(dd, item['cx'], item['cy'])
time.sleep(3.0)
wins3 = dump_wins('after-item-click')

# step5: 登录框?
dlg = next((w for w in wins3 if 700 <= w['w'] <= 980 and 470 <= w['h'] <= 680 and w['hwnd'] != wins3[0]['hwnd']), None)
print('login dlg:', dlg and (hex(dlg['hwnd']), dlg['w'], dlg['h']))
if dlg:
    img4 = g._shot(dlg['hwnd'])
    img4.save(r'C:/Users/<user>\AppData\Local\Temp\_em_login.png')
    w4 = g._ocr(img4)
    print('[login] words:', [(w['text'], round(w['cx']), round(w['cy'])) for w in w4[:20]])
    btn = g._find(w4, r'^登\s*录$')
    print('login btn:', btn and (btn['text'], round(btn['cx']), round(btn['cy'])))
    if btn:
        g._click_win(dlg, btn['cx'], btn['cy'])
        time.sleep(3.0)
        dump_wins('after-login')

# step6: 主窗下半部找 tab
img5 = g._shot(main['hwnd'])
img5.save(r'C:/Users/<user>\AppData\Local\Temp\_em_step6.png')
words_in(img5, 0.55, 1.0, 'lower-after')
tab = g._find(g._ocr(img5), r'资金持仓', band=(0.55, 1.0))
print('tab 资金持仓:', tab and (tab['text'], round(tab['cx']), round(tab['cy'])))
