# -*- coding: utf-8 -*-
"""生成工作台 iOS 应用图标与启动图。

风格与工作台移动端一致：深墨绿底 + 薄荷辉光 + 金色点缀，中心一枚极简 W 字标。
不是 AI 出图，纯几何绘制，缩小到 60pt 依然干净。

运行：
    python tools/make_icon.py
输出：
    ios/App/App/Assets.xcassets/AppIcon.appiconset/AppIcon-512@2x.png  (1024)
    ios/App/App/Assets.xcassets/Splash.imageset/splash-2732x2732*.png
    www/icon.png
    ios/App/App/public/icon.png
"""
import os

from PIL import Image, ImageDraw, ImageFilter

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
S = 2048            # 先画 2 倍再缩小，边缘更干净
ICON = 1024


def lerp(a, b, t):
    return tuple(round(a[i] + (b[i] - a[i]) * t) for i in range(3))


def gradient(size, top, bottom, angle="diag"):
    """顶到底 / 对角渐变，逐行画，2048 行开销可以忽略。"""
    img = Image.new("RGB", (size, size), top)
    d = ImageDraw.Draw(img)
    for y in range(size):
        t = y / (size - 1)
        d.line([(0, y), (size, y)], fill=lerp(top, bottom, t))
    if angle == "diag":
        # 叠一层极淡的斜向高光，避免纯线性渐变发闷
        hi = Image.new("L", (size, size), 0)
        hd = ImageDraw.Draw(hi)
        hd.polygon([(0, 0), (size, 0), (0, size)], fill=18)
        img = Image.composite(Image.new("RGB", (size, size), (255, 255, 255)), img, hi.filter(
            ImageFilter.GaussianBlur(60)))
    return img


def glow(img, cx, cy, rx, ry, color, alpha):
    mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(mask).ellipse([cx - rx, cy - ry, cx + rx, cy + ry], fill=alpha)
    mask = mask.filter(ImageFilter.GaussianBlur(S // 8))
    return Image.composite(Image.new("RGB", (S, S), color), img, mask)


def w_mark(size, stroke, top_color, bottom_color):
    """W 字标：三条折线 + 圆头，返回 RGBA 图层（含柔和外发光）。"""
    layer = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    mask = Image.new("L", (size, size), 0)
    md = ImageDraw.Draw(mask)
    k = size / 2048
    pts = [(528 * k, 677 * k), (774 * k, 1394 * k), (1024 * k, 1008 * k),
           (1274 * k, 1394 * k), (1520 * k, 677 * k)]
    w = int(stroke * k)
    md.line(pts, fill=255, width=w, joint="curve")
    for p in (pts[0], pts[-1]):          # 两端补圆头
        md.ellipse([p[0] - w / 2, p[1] - w / 2, p[0] + w / 2, p[1] + w / 2], fill=255)

    # 字标本身的竖向渐变（薄荷 → 近白）
    grad = Image.new("RGB", (size, size))
    gd = ImageDraw.Draw(grad)
    for y in range(size):
        gd.line([(0, y), (size, y)], fill=lerp(top_color, bottom_color, y / (size - 1)))
    layer.paste(grad, (0, 0), mask)

    # 外发光
    halo = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    hm = mask.filter(ImageFilter.GaussianBlur(int(46 * k)))
    halo.paste(Image.new("RGB", (size, size), (92, 240, 187)), (0, 0), hm)
    halo.putalpha(hm.point(lambda v: int(v * 0.42)))
    return Image.alpha_composite(halo, layer)


def build_icon():
    img = gradient(S, (24, 56, 56), (8, 22, 30))
    img = glow(img, 300, 280, 560, 500, (60, 226, 174), 78)      # 薄荷
    img = glow(img, 1780, 1720, 620, 560, (255, 203, 120), 40)   # 金色

    img = img.convert("RGBA")
    # 右上角金色圆点做点缀；不放同心圆，小尺寸下更干净
    img = Image.alpha_composite(img, w_mark(S, 112, (156, 252, 217), (255, 255, 255)))

    dot = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    dd = ImageDraw.Draw(dot)
    dd.ellipse([1612, 548, 1708, 644], fill=(255, 210, 125, 255))
    glowdot = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glowdot)
    gd.ellipse([1570, 506, 1750, 686], fill=(255, 210, 125, 100))
    img = Image.alpha_composite(img, glowdot.filter(ImageFilter.GaussianBlur(38)))
    img = Image.alpha_composite(img, dot)

    return img.convert("RGB").resize((ICON, ICON), Image.LANCZOS)


def build_splash(icon):
    # 启动图：纯净深墨绿 + 居中字标。用纯色而不是渐变，PNG 体积极小，
    # 也避免 2732px 大图上出现色带 / 抖动噪点。
    img = Image.new("RGBA", (S, S), (13, 37, 39, 255))
    mark = w_mark(S, 112, (150, 250, 214), (255, 255, 255))
    small = mark.resize((int(S * 0.58), int(S * 0.58)), Image.LANCZOS)
    off = (S - small.width) // 2
    img.alpha_composite(small, (off, off))
    d = ImageDraw.Draw(img)
    cx, cy, r = off + 1660 * 0.58, off + 596 * 0.58, 48 * 0.58
    d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(255, 210, 125, 255))
    # 2048 足够覆盖 3x 屏幕，体积控制在 ~130KB（2732 会到 200KB+）
    return img.convert("RGB").resize((2048, 2048), Image.LANCZOS)


def main():
    icon = build_icon()
    targets = [
        "ios/App/App/Assets.xcassets/AppIcon.appiconset/AppIcon-512@2x.png",
        "www/icon.png",
        "ios/App/App/public/icon.png",
    ]
    for rel in targets:
        p = os.path.join(BASE, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        icon.save(p, "PNG", optimize=True)
        print("icon  ->", rel)

    splash = build_splash(icon)
    for name in ("splash-2732x2732.png", "splash-2732x2732-1.png", "splash-2732x2732-2.png"):
        p = os.path.join(BASE, "ios/App/App/Assets.xcassets/Splash.imageset", name)
        splash.save(p, "PNG", optimize=True)
        print("splash->", os.path.relpath(p, BASE))


if __name__ == "__main__":
    main()
