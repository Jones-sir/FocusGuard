# -*- coding: utf-8 -*-
"""Generate FocusGuard icon assets (PNG for tray + multi-size ICO for exe)."""
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent
ASSETS = ROOT / "assets"
ASSETS.mkdir(exist_ok=True)
SIZE = 512
SS = 2  # supersampling


def font(size: int):
    for name in ("msyhbd.ttc", "msyh.ttc", "simhei.ttf"):
        p = Path(r"C:/Windows/Fonts") / name
        if p.exists():
            try:
                return ImageFont.truetype(str(p), size)
            except Exception:
                pass
    return ImageFont.load_default()


def rounded_mask(size: int, box, radius: int):
    m = Image.new("L", (size, size), 0)
    d = ImageDraw.Draw(m)
    d.rounded_rectangle(box, radius=radius, fill=255)
    return m


def build():
    n = SIZE * SS
    # Vertical green gradient
    grad = Image.new("RGB", (1, n))
    top, bot = (34, 197, 94), (21, 128, 61)
    for y in range(n):
        t = y / (n - 1)
        grad.putpixel((0, y), tuple(int(top[i] * (1 - t) + bot[i] * t) for i in range(3)))
    grad = grad.resize((n, n))
    bg = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    pad = int(n * 0.045)
    mask = rounded_mask(n, (pad, pad, n - pad, n - pad), int(n * 0.22))
    bg.paste(grad, (0, 0), mask)

    d = ImageDraw.Draw(bg)
    # subtle inner highlight rim
    d.rounded_rectangle((pad + int(n * 0.02), pad + int(n * 0.02), n - pad - int(n * 0.02), n - pad - int(n * 0.02)),
                        radius=int(n * 0.20), outline=(134, 239, 172, 110), width=max(2, int(n * 0.012)))
    # White glyph, optically centred
    f = font(int(n * 0.58))
    text = "专"
    box = d.textbbox((0, 0), text, font=f)
    tw, th = box[2] - box[0], box[3] - box[1]
    x = (n - tw) / 2 - box[0]
    y = (n - th) / 2 - box[1] - int(n * 0.012)
    d.text((x + int(n * 0.012), y + int(n * 0.018)), text, font=f, fill=(6, 78, 59, 110))
    d.text((x, y), text, font=f, fill=(255, 255, 255, 255))

    icon = bg.resize((SIZE, SIZE), Image.LANCZOS)
    icon.save(ASSETS / "icon.png")
    icon.save(ASSETS / "icon.ico", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    icon.resize((128, 128), Image.LANCZOS).save(ASSETS / "icon_preview.png")
    print("icons written to", ASSETS)


if __name__ == "__main__":
    build()
