"""
Draw a share image (1200×630) for every occupation page.

When someone shares /yrke/<slug>/ on LinkedIn, Facebook or in a chat, the
preview shows the occupation and its score instead of the generic og.png.

Reads site/data.json. Writes site/og/<slug>.png. Needs Pillow, which is only
used here, so it lives in the optional "og" dependency group:

    uv run --group og python build_og.py

The images are not checked in CI (Pillow versions can differ by a few bytes);
run this script after the scores change and commit the result.
"""

import json
import os

from PIL import Image, ImageDraw, ImageFont

from build_pages import band, exposure_rgb, lower_first

W, H = 1200, 630
PAD = 72
BG = (8, 8, 13)
FG = (226, 228, 234)
FG2 = (139, 141, 154)
FG3 = (90, 92, 106)
OUT_DIR = os.path.join("site", "og")
FONT_DIR = os.path.join("assets", "fonts")


def font(weight, size):
    return ImageFont.truetype(os.path.join(FONT_DIR, f"Inter-{weight}.ttf"), size)


def wrap(draw, text, fnt, max_width):
    """Split text into lines that fit max_width at spaces. A word that is too
    long on its own is split after a hyphen if it has one."""
    words = []
    for w in text.split(" "):
        if draw.textlength(w, font=fnt) > max_width and "-" in w[:-1]:
            head, tail = w.split("-", 1)
            words += [head + "-", tail]
        else:
            words.append(w)
    lines, line = [], ""
    for w in words:
        trial = f"{line} {w}" if line and not line.endswith("-") else line + w
        if not line or draw.textlength(trial, font=fnt) <= max_width:
            line = trial
        else:
            lines.append(line)
            line = w
    lines.append(line)
    return lines


def fit_title(draw, title, max_width, max_lines=2):
    """Largest font size at which the title fits in max_lines lines."""
    for size in (72, 64, 56, 50, 44, 40, 36, 32):
        fnt = font("Bold", size)
        lines = wrap(draw, title, fnt, max_width)
        if len(lines) <= max_lines and all(draw.textlength(l, font=fnt) <= max_width for l in lines):
            return fnt, lines
    return fnt, lines


def gradient_bar(img, x, y, w, h):
    px = img.load()
    for i in range(w):
        rgb = exposure_rgb(i / (w - 1) * 10)
        for j in range(h):
            px[x + i, y + j] = rgb


def draw_card(d, lower_share):
    img = Image.new("RGB", (W, H), BG)
    draw = ImageDraw.Draw(img)
    exp = d["exposure"]
    rgb = exposure_rgb(exp)
    band_name, _ = band(exp)

    # Accent strip on the left in the score colour
    draw.rectangle([0, 0, 10, H], fill=rgb)

    draw.text((PAD, PAD - 6), "KI-TRUSSELEN", font=font("Bold", 22), fill=FG3)

    # Score block on the right
    score_font = font("Bold", 190)
    score = str(exp)
    sw = draw.textlength(score, font=score_font)
    small = font("Bold", 52)
    tw = draw.textlength("/10", font=small)
    right = W - PAD
    draw.text((right - tw, 168 + 104), "/10", font=small, fill=FG3)
    draw.text((right - tw - sw - 6, 140), score, font=score_font, fill=rgb)
    label = f"{band_name} KI-eksponering"
    lf = font("Medium", 26)
    draw.text((right - draw.textlength(label, font=lf), 360), label, font=lf, fill=FG2)

    # Question and title on the left
    text_w = right - tw - sw - 60 - PAD
    draw.text((PAD, 150), "Hva betyr KI for jobben som", font=font("Medium", 30), fill=FG2)
    tfont, lines = fit_title(draw, lower_first(d["title"]) + "?", text_w)
    y = 200
    for line in lines:
        draw.text((PAD, y), line, font=tfont, fill=FG)
        y += int(tfont.size * 1.15)

    # Scale with marker
    bar_y, bar_h = 452, 12
    gradient_bar(img, PAD, bar_y, W - 2 * PAD, bar_h)
    mx = PAD + round((W - 2 * PAD) * exp / 10)
    draw.rounded_rectangle([mx - 4, bar_y - 9, mx + 4, bar_y + bar_h + 9], radius=3, fill=(255, 255, 255),
                           outline=BG, width=3)
    sf = font("Medium", 20)
    draw.text((PAD, bar_y + 28), "0 Trygg", font=sf, fill=FG3)
    t = "10 Svært eksponert"
    draw.text((W - PAD - draw.textlength(t, font=sf), bar_y + 28), t, font=sf, fill=FG3)

    # Footer
    ff = font("Medium", 24)
    share = f"{round(lower_share * 100)} % av sysselsatte i Norge jobber i yrker med lavere eksponering"
    draw.text((PAD, H - PAD - 18), share, font=ff, fill=FG2)
    url = "kitrusselen.vercel.app"
    draw.text((W - PAD - draw.textlength(url, font=ff), H - PAD - 18), url, font=ff, fill=FG3)

    # A palette image is a fraction of the size and looks the same here
    return img.quantize(colors=96, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE)


def main():
    with open("site/data.json", encoding="utf-8") as f:
        occupations = json.load(f)

    total = sum(d["jobs"] or 0 for d in occupations) or 1
    os.makedirs(OUT_DIR, exist_ok=True)
    slugs = set()
    for d in occupations:
        lower = sum(o["jobs"] or 0 for o in occupations if o["exposure"] < d["exposure"]) / total
        draw_card(d, lower).save(os.path.join(OUT_DIR, f"{d['slug']}.png"), optimize=False)
        slugs.add(d["slug"])

    # Remove images for occupations that no longer exist
    for name in os.listdir(OUT_DIR):
        if name.endswith(".png") and name[:-4] not in slugs:
            os.remove(os.path.join(OUT_DIR, name))

    print(f"Wrote {len(slugs)} share images to {OUT_DIR}/")


if __name__ == "__main__":
    main()
