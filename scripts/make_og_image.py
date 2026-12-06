"""生成官网社交分享图 metatest-landing/og-image.jpg（1200×630，<300KB）。

依赖 Pillow（仅构建期需要）：pip install pillow
用法：python scripts/make_og_image.py

设计约束：
* 尺寸符合 Open Graph / Twitter summary_large_image 推荐比例（1.91:1）；
* 配色取官网 :root 变量（--bg / --brand / --accent / --muted），不引入新色；
* 文字全部来自本仓库公开信息，不放本机路径、真实项目名或任何内部标识。
"""

from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

W, H = 1200, 630
BG = (10, 14, 26)
BG_SOFT = (17, 23, 48)
CARD = (20, 27, 56)
CARD_2 = (26, 35, 72)
LINE = (255, 255, 255, 28)
TEXT = (232, 236, 255)
MUTED = (154, 166, 212)
BRAND = (31, 111, 235)
BRAND_2 = (90, 140, 255)
ACCENT = (52, 211, 153)

OUT = Path(__file__).resolve().parent.parent / "metatest-landing" / "og-image.jpg"

FONT_DIR = Path("C:/Windows/Fonts")


def font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    """优先中文黑体（雅黑），缺失时退回 Arial / DejaVu。"""
    candidates = (
        [FONT_DIR / "msyhbd.ttc", FONT_DIR / "msyh.ttc"] if bold
        else [FONT_DIR / "msyh.ttc", FONT_DIR / "msyhbd.ttc"]
    )
    for p in candidates:
        if p.exists():
            return ImageFont.truetype(str(p), size)
    for name in ("arialbd.ttf" if bold else "arial.ttf", "DejaVuSans-Bold.ttf", "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def glow(size, center, radius, color, alpha):
    """在透明层上画一个径向光斑，再模糊叠加，模拟 CSS radial-gradient。"""
    layer = Image.new("RGBA", size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    steps = 48
    for i in range(steps, 0, -1):
        r = radius * i / steps
        a = int(alpha * (1 - i / steps) ** 1.4)
        d.ellipse(
            [center[0] - r, center[1] - r, center[0] + r, center[1] + r],
            fill=color + (a,),
        )
    return layer.filter(ImageFilter.GaussianBlur(60))


def rounded(draw, box, radius, fill=None, outline=None, width=1):
    draw.rounded_rectangle(box, radius=radius, fill=fill, outline=outline, width=width)


def build() -> Path:
    img = Image.new("RGB", (W, H), BG)
    img = Image.alpha_composite(
        img.convert("RGBA"),
        glow((W, H), (980, -60), 620, (22, 48, 107), 190),
    )
    img = Image.alpha_composite(
        img.convert("RGBA"),
        glow((W, H), (-80, 40), 520, (15, 42, 92), 150),
    )
    d = ImageDraw.Draw(img)

    pad = 68

    # ---- 品牌 ----
    mark = [pad, pad, pad + 40, pad + 40]
    rounded(d, mark, 11, fill=BRAND)
    d.text((pad + 20, pad + 20), "M", font=font(23, True), fill=(255, 255, 255), anchor="mm")
    d.text((pad + 54, pad + 20), "MetaTest", font=font(24, True), fill=TEXT, anchor="lm")

    # ---- 主标题 ----
    y = 158
    d.text((pad, y), "测试都通过了，", font=font(50, True), fill=TEXT, anchor="la")
    d.text((pad, y + 66), "它们真能抓出 bug 吗？", font=font(50, True), fill=ACCENT, anchor="la")

    # ---- 副标题 ----
    d.text(
        (pad, y + 150),
        "覆盖率只说明代码被执行过，不说明结果被验证过。",
        font=font(20),
        fill=MUTED,
        anchor="la",
    )
    d.text(
        (pad, y + 186),
        "MetaTest 用变异测试把「测试有效性」量化成分数。",
        font=font(20),
        fill=MUTED,
        anchor="la",
    )

    # ---- 特性标签 ----
    chips = ["变异得分", "flaky / 弱断言", "元测试自检", "Python · Java · C"]
    cx, cy = pad, y + 246
    for text in chips:
        f = font(16)
        tw = d.textlength(text, font=f)
        w = int(tw) + 30
        rounded(d, [cx, cy, cx + w, cy + 38], 19, fill=None, outline=LINE, width=1)
        d.text((cx + 15, cy + 19), text, font=f, fill=MUTED, anchor="lm")
        cx += w + 12

    # ---- 右下：得分卡 ----
    card = [752, 150, 1132, 470]
    rounded(d, card, 20, fill=CARD, outline=LINE, width=1)

    cx0, cy0 = 942, 252
    r = 74
    d.arc([cx0 - r, cy0 - r, cx0 + r, cy0 + r], start=0, end=360, width=14, fill=CARD_2)
    d.arc([cx0 - r, cy0 - r, cx0 + r, cy0 + r], start=-90, end=-90 + 330, width=14, fill=ACCENT)
    d.text((cx0, cy0 - 10), "91.7", font=font(48, True), fill=TEXT, anchor="mm")
    d.text((cx0, cy0 + 32), "变异得分", font=font(15), fill=MUTED, anchor="mm")

    # 分隔线 + 两条关键指标（成组水平居中）
    d.line([(card[0] + 36, 372), (card[2] - 36, 372)], fill=LINE, width=1)
    f_num, f_lbl = font(24, True), font(15)
    gap, sep = 8, 46
    w1 = d.textlength("11", font=f_num) + gap + d.textlength("killed", font=f_lbl)
    w2 = d.textlength("1", font=f_num) + gap + d.textlength("survived", font=f_lbl)
    x = card[0] + (card[2] - card[0] - (w1 + sep + w2)) / 2
    for num, label, color in (("11", "killed", ACCENT), ("1", "survived", (251, 191, 36))):
        d.text((x, 404), num, font=f_num, fill=color, anchor="lm")
        x += d.textlength(num, font=f_num) + gap
        d.text((x, 406), label, font=f_lbl, fill=MUTED, anchor="lm")
        x += d.textlength(label, font=f_lbl) + sep
    d.text((cx0, 444), "门禁 85% · 达到门槛", font=font(14), fill=MUTED, anchor="mm")

    # ---- 页脚 ----
    d.text(
        (pad, H - 76),
        "github.com/xiaoyaozisheng/MetaTest",
        font=font(17),
        fill=(125, 180, 255),
        anchor="la",
    )
    d.text((pad, H - 44), "开源 · 测试有效性评估平台", font=font(15), fill=MUTED, anchor="la")

    out = OUT
    img.convert("RGB").save(out, "JPEG", quality=90, optimize=True, progressive=True)
    return out


if __name__ == "__main__":
    p = build()
    kb = p.stat().st_size / 1024
    im = Image.open(p)
    print(f"{p}  {im.size[0]}x{im.size[1]}  {kb:.0f} KB")
    if im.size != (W, H) or kb > 300:
        sys.exit("尺寸或体积不符合要求")
