# SPDX-License-Identifier: AGPL-3.0-or-later
"""./tgemu diagram: docs/diagrams/devices.svg, how each device is simulated. Its words are in parts/devices.toml.

The same words make the same file on every computer: text is measured with a table, not with the fonts that are there.
"""

import base64
import hashlib
import io
import re
import sys
import tomllib
from html import escape

from chain.paths import ROOT

ART, FILE = ROOT / "docs/art", ROOT / "docs/diagrams/devices.svg"
SHOWN, SHARP = 132, 396  # px: how large a device's picture is, and for screens with three pixels in the place of one
# How wide DejaVu Sans is from the space to the tilde, in 1/100 em: the widest of the usual system fonts, so others fit too
WIDTHS = [
    *(32, 40, 46, 84, 64, 95, 78, 27, 39, 39, 50, 84, 32, 36, 32, 34, 64, 64, 64, 64, 64, 64, 64, 64, 64, 64, 34, 34, 84, 84, 84, 53),
    *(100, 68, 69, 70, 77, 63, 58, 77, 75, 29, 29, 66, 56, 86, 75, 79, 60, 79, 69, 63, 61, 73, 68, 99, 69, 61, 69, 39, 34, 39, 84, 50),
    *(50, 61, 63, 55, 63, 62, 35, 63, 63, 28, 28, 58, 28, 97, 63, 61, 63, 63, 41, 52, 39, 63, 59, 82, 59, 59, 52, 64, 34, 64, 84),
]
BOLD = 1.13
SIZES = {"": 13, "b": 13, "t": 17, "m": 12}
LINE, GAP, EDGE = 21, 16, 18  # px: between lines of text, between blocks, from a block to what is in it
WIDTH, WHAT, HOW = 776, 190, 392  # px: of all, where the two columns start
STYLE = """
svg{--fg:#1f2328;--mu:#59636e;--bg:#f1f3f5;--ok:#1a7f37;--up:#9a6700;font-family:system-ui,sans-serif}
@media(prefers-color-scheme:dark){svg{--fg:#e6edf3;--mu:#9198a1;--bg:#21262d;--ok:#3fb950;--up:#d29922}
image{filter:drop-shadow(0 0 1px #c9d1d9) drop-shadow(0 0 1px #c9d1d9)}}
text{fill:var(--fg);font-size:13px}.b{font-weight:600}.t{font-weight:600;font-size:17px}.m{fill:var(--mu);font-size:12px}
.d{fill:var(--bg)}.r{fill:var(--ok)}.u{fill:var(--up)}
"""


def text(words, x, y, room, kind=""):
    """One line of text. Ends the program if it is wider than its room."""
    if odd := [c for c in words if not " " <= c <= "~"]:
        sys.exit(f"diagram: {odd[0]!r} in {words!r}: only plain ASCII can be measured")
    wide = sum(WIDTHS[ord(c) - 32] for c in words) / 100 * SIZES[kind] * (BOLD if kind in ("b", "t") else 1)
    if wide > room:
        sys.exit(f"diagram: {words!r} is {wide:.0f} px wide and has {room:.0f}: make it shorter")
    return f'<text{f" class={chr(34)}{kind}{chr(34)}" if kind else ""} x="{x}" y="{y}">{escape(words)}</text>'


def small(file):
    """A drawing without its empty margins, as large as it can be in a square of SHARP."""
    from PIL import Image

    with Image.open(file) as opened:
        drawing = opened.convert("RGBA")
    seen = drawing.getchannel("A").point(lambda alpha: 255 * (alpha > 16)).getbbox()  # not the odd faint pixel at the edge
    drawing = drawing.crop(seen)
    scale = SHARP / max(drawing.size)
    drawing = drawing.resize([max(1, round(side * scale)) for side in drawing.size], Image.Resampling.LANCZOS)
    square = Image.new("RGBA", (SHARP, SHARP))
    square.paste(drawing, ((SHARP - drawing.width) // 2, (SHARP - drawing.height) // 2))
    out = io.BytesIO()
    square.quantize(128, Image.Quantize.FASTOCTREE).save(out, "PNG", optimize=True)
    return out.getvalue()


def block(said, y):
    """One device, and where it ends."""
    lists = (("Runs", "r", said["runs"]), ("Imitated", "u", said["imitated"]))
    height = 2 * EDGE + sum(LINE * (len(lines) + 1) for _, _, lines in lists) + 6
    data = base64.b64encode(small(ART / f"{said['art']}.png")).decode()
    top = y + (height - SHOWN - 26) / 2
    out = [
        f'<rect class="d" x="0" y="{y}" width="{WIDTH}" height="{height}" rx="10"/>',
        f'<image x="{EDGE}" y="{top + 26:g}" width="{SHOWN}" height="{SHOWN}" href="data:image/png;base64,{data}"/>',
        text(said["name"], EDGE, round(top + 12), WHAT - EDGE + 6, "t"),
    ]
    at = y + EDGE + 12
    for title, mark, lines in lists:
        out.append(f'<rect class="{mark}" x="{WHAT - 13}" y="{at - 11}" width="3" height="{LINE * (len(lines) + 1) - 7}"/>')
        out.append(text(title, WHAT, at, 200, "m"))
        for what, how in lines:
            at += LINE
            out += [text(what, WHAT, at, HOW - WHAT - 10, "b"), text(how, HOW, at, WIDTH - HOW - EDGE)]
        at += LINE + 6
    return out, y + height


def draw():
    out, y = [], 0
    for said in tomllib.loads((ROOT / "parts/devices.toml").read_text()).values():
        new, y = block(said, y)
        out, y = out + new, y + GAP
    label = "How each device is simulated: what runs, and what is imitated"
    head = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {WIDTH} {y - GAP}" role="img" aria-label="{label}">'
    return "\n".join([f"{head}<style>{STYLE}</style>", *out, "</svg>"]) + "\n"


def pixels(text):
    """The text with its pictures unpacked: two versions of zlib pack the same picture in two ways."""
    from PIL import Image

    def unpacked(found):
        with Image.open(io.BytesIO(base64.b64decode(found[1]))) as picture:
            return hashlib.sha256(picture.convert("RGBA").tobytes()).hexdigest()

    return re.sub(r"data:image/png;base64,([^\"]+)", unpacked, text)


def diagram(check):
    """check: only say whether it is as its words make it."""
    now = draw()
    if FILE.exists() and pixels(FILE.read_text()) == pixels(now):
        return 0
    print(f"{FILE.relative_to(ROOT)} {'is not what its words make: ./tgemu diagram' if check else 'written'}")
    if not check:
        FILE.parent.mkdir(exist_ok=True)
        FILE.write_text(now)
    return int(check)
