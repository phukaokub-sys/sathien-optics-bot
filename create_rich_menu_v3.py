"""Rich menu v3 (Nov 2026): one calm sheet, 6 clear buttons, no section headings.
Run:  python create_rich_menu_v3.py   -> writes rich_menu_v3.jpg (2500x1686)"""
import os, math
from PIL import Image, ImageDraw, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
S = 2                                   # supersample for smooth lines
W, H = 2500 * S, 1686 * S
INK = (27, 39, 64); INK_2 = (34, 52, 82); COAT = (30, 107, 122)
WHITE = (255, 255, 255); SOFT = (184, 199, 218); LINE = (255, 255, 255, 30); TORT = (201, 151, 104)

font = lambda w, size: ImageFont.truetype(os.path.join(HERE, "fonts", f"Prompt-{w}.ttf"), size * S)
F_LABEL, F_SUB = font("SemiBold", 104), font("Medium", 56)

BUTTONS = [  # (label, sub, icon, highlight)
    ("เช็กสถานะแว่น", "แว่นเสร็จหรือยัง", "glasses", True),
    ("โปรโมชั่น", "แพ็กเกจล่าสุด", "tag", False),
    ("บูทสัปดาห์นี้", "ไปออกบูทที่ไหน", "pin", False),
    ("แผนที่ร้าน", "นำทาง Google Maps", "nav", False),
    ("ดูแลแว่นฟรี", "ดัดทรง เปลี่ยนแป้นจมูก", "spark", False),
    ("โทรหาร้าน", "คุณนก · คุณเสถียร", "phone", False),
]

img = Image.new("RGB", (W, H), INK)
d = ImageDraw.Draw(img, "RGBA")
# soft diagonal light so the sheet doesn't look flat
for y in range(H):
    t = y / H
    d.line([(0, y), (W, y)], fill=(int(INK[0] + (INK_2[0] - INK[0]) * t), int(INK[1] + (INK_2[1] - INK[1]) * t), int(INK[2] + (INK_2[2] - INK[2]) * t)))

cw, ch = W // 3, H // 2
STROKE = 11 * S

def ring(cx, cy, r, fill=None, outline=None, width=STROKE):
    d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=fill, outline=outline, width=width)

def icon(kind, cx, cy, color):
    u = 26 * S  # unit
    w = STROKE
    if kind == "glasses":
        for dx in (-2.3, 2.3):
            d.rounded_rectangle([cx + (dx - 1.9) * u, cy - 1.4 * u, cx + (dx + 1.9) * u, cy + 1.5 * u], radius=1.3 * u, outline=color, width=w)
        d.arc([cx - 0.6 * u, cy - 1.0 * u, cx + 0.6 * u, cy + 0.4 * u], 200, 340, fill=color, width=w)
        d.line([cx - 4.2 * u, cy - 0.6 * u, cx - 5.4 * u, cy - 1.6 * u], fill=color, width=w)
        d.line([cx + 4.2 * u, cy - 0.6 * u, cx + 5.4 * u, cy - 1.6 * u], fill=color, width=w)
        # check badge
        bx, by = cx + 4.2 * u, cy + 2.0 * u
        ring(bx, by, 1.5 * u, fill=TORT)
        d.line([bx - 0.7 * u, by, bx - 0.15 * u, by + 0.6 * u, bx + 0.8 * u, by - 0.6 * u], fill=INK, width=int(w * .9), joint="curve")
    elif kind == "tag":
        pts = [(cx - 3.2 * u, cy - 3.2 * u), (cx + 0.3 * u, cy - 3.2 * u), (cx + 3.4 * u, cy - 0.1 * u),
               (cx - 0.1 * u, cy + 3.4 * u), (cx - 3.2 * u, cy + 0.3 * u)]
        d.line(pts + [pts[0]], fill=color, width=w, joint="curve")
        ring(cx - 1.7 * u, cy - 1.7 * u, 0.55 * u, outline=color, width=int(w * .8))
    elif kind == "pin":
        r, ccy = 2.5 * u, cy - 1.0 * u
        tip = (cx, cy + 3.6 * u)
        pts = [tip]
        for deg in range(212, -33, -4):     # from lower-left, over the top, to lower-right
            a = math.radians(deg)
            pts.append((cx + r * math.cos(a), ccy - r * math.sin(a)))
        pts.append(tip)
        d.line(pts, fill=color, width=w, joint="curve")
        ring(cx, ccy, 0.9 * u, outline=color, width=int(w * .8))
    elif kind == "nav":
        ring(cx, cy, 3.4 * u, outline=color)
        ang = math.radians(-45)
        tipx, tipy = cx + 2.1 * u * math.cos(ang), cy + 2.1 * u * math.sin(ang)
        tailx, taily = cx - 2.1 * u * math.cos(ang), cy - 2.1 * u * math.sin(ang)
        px_, py_ = 0.75 * u * math.cos(ang + math.pi / 2), 0.75 * u * math.sin(ang + math.pi / 2)
        d.polygon([(tipx, tipy), (cx + px_, cy + py_), (cx, cy), (cx - px_, cy - py_)], fill=color)
        d.polygon([(tailx, taily), (cx + px_, cy + py_), (cx, cy), (cx - px_, cy - py_)], outline=color, width=int(w * .7))
    elif kind == "spark":
        def star(x, y, r):
            k = r * 0.28
            d.polygon([(x, y - r), (x + k, y - k), (x + r, y), (x + k, y + k), (x, y + r), (x - k, y + k), (x - r, y), (x - k, y - k)], outline=color, width=int(w * .8))
        star(cx - 0.6 * u, cy + 0.4 * u, 2.6 * u)
        star(cx + 2.4 * u, cy - 2.2 * u, 1.1 * u)
    elif kind == "phone":
        d.rounded_rectangle([cx - 1.9 * u, cy - 3.4 * u, cx + 1.9 * u, cy + 3.4 * u], radius=0.7 * u, outline=color, width=w)
        d.line([cx - 0.5 * u, cy + 2.4 * u, cx + 0.5 * u, cy + 2.4 * u], fill=color, width=w)
        for i, rr in enumerate((1.2, 2.2)):
            d.arc([cx + 1.6 * u - rr * u, cy - 3.0 * u - rr * u, cx + 1.6 * u + rr * u, cy - 3.0 * u + rr * u], 300, 360, fill=SOFT, width=int(w * .8))

for i, (label, sub, kind, hi) in enumerate(BUTTONS):
    col, row = i % 3, i // 3
    x0, y0 = col * cw, row * ch
    cx, cy = x0 + cw // 2, y0 + ch // 2
    if hi:
        pad = 26 * S
        d.rounded_rectangle([x0 + pad, y0 + pad, x0 + cw - pad, y0 + ch - pad], radius=56 * S, fill=(*COAT, 255))
    # icon disc
    icy = cy - 150 * S
    ring(cx, icy, 150 * S, fill=(255, 255, 255, 38 if hi else 18))
    icon(kind, cx, icy, WHITE)
    # labels
    d.text((cx, cy + 115 * S), label, font=F_LABEL, fill=WHITE, anchor="mm")
    d.text((cx, cy + 215 * S), sub, font=F_SUB, fill=(222, 236, 240) if hi else SOFT, anchor="mm")

# hairline grid (skip around the highlighted cell)
for c in (1, 2):
    d.line([(c * cw, 70 * S), (c * cw, H - 70 * S)], fill=LINE, width=2 * S)
d.line([(70 * S, ch), (W - 70 * S, ch)], fill=LINE, width=2 * S)

out = img.resize((2500, 1686), Image.LANCZOS)
out.save(os.path.join(HERE, "rich_menu_v3.jpg"), "JPEG", quality=90, optimize=True)
print("saved rich_menu_v3.jpg", os.path.getsize(os.path.join(HERE, "rich_menu_v3.jpg")) // 1024, "KB")
