# SPDX-License-Identifier: AGPL-3.0-or-later
"""Made-up streams of a PC's screen, in the shapes that encoders give them. Each picture has its number in it, as black and white
squares, and three known colours: whoever looks at the goggles' picture can say which one it is, and that it is one.
"""

import pathlib
import shutil
import subprocess

W, H, FPS = 1920, 1080, 100
SQUARE, BITS, CHECK = 32, 12, 4  # px; the squares lie side by side from the top left corner: white, black, the number, the check
COLOURS = {"left": (200, 60, 40), "middle": (40, 160, 70), "right": (50, 80, 190)}  # each a third of the picture, below the squares
LOOK_Y = 120  # a row where only they are


def squares(number):
    """The number as 0 and 1, what is read back by `number_in`."""
    check = (number * 7 + 3) % (1 << CHECK)
    bits = [1, 0] + [number >> n & 1 for n in range(BITS)] + [check >> n & 1 for n in range(CHECK)]
    return bits


def number_in(levels):
    """The number from the brightness (0 to 255) of each square's middle; None: no such picture, black for one."""
    bits = [int(level > 128) for level in levels]
    number = sum(bit << n for n, bit in enumerate(bits[2 : 2 + BITS]))
    return number if len(bits) == 2 + BITS + CHECK and bits == squares(number) else None


def _pictures(count, moving, black):
    import numpy as np  # here: it starts threads, and chain.alone.isolate() has to come before those

    rng = np.random.default_rng(1)
    base = np.zeros((H, W, 3), np.uint8)
    for n, colour in enumerate(COLOURS.values()):
        base[:, n * W // 3 : (n + 1) * W // 3] = colour
    noise = np.repeat(np.repeat(rng.integers(40, 216, (H // 4, W // 4, 1), np.uint8), 2, 0), 2, 1)
    for number in range(count):
        picture = base.copy() if not black else np.zeros_like(base)
        if not black:
            if moving:  # a world that turns: hard enough for an encoder to need its bitrate
                picture[H // 2 :, : W // 2] = np.roll(noise, number * 6, 1)
                picture[H // 2 :, W // 2 :] = np.roll(noise, -number * 4, 0)
            for n, bit in enumerate(squares(number)):
                picture[:SQUARE, n * SQUARE : (n + 1) * SQUARE] = 255 * bit
        yield picture.tobytes()


def clip(
    path, count=200, moving=True, black=False, mbit=20.0, padded=False, slices=1, key=100, one_picture_buffer=True, codec="h264", block=8
):
    """An Annex B stream of `count` pictures at 100 a second.

    padded: a constant bitrate, filled up with filler units (H.264 type 12), as hardware encoders do.
    block: HEVC's smallest one. With 16 an encoder codes 1088 lines, as some hardware does.
    one_picture_buffer: no picture is much larger than the others; without it a keyframe is several times their size."""
    path, ffmpeg = pathlib.Path(path), shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("no ffmpeg: ./tgemu setup")
    path.parent.mkdir(parents=True, exist_ok=True)
    rate = f"{mbit}M"
    buffer = f"{mbit * 1000 / FPS * (1.5 if one_picture_buffer else 25):.0f}k"
    hrd = ":nal-hrd=cbr" if padded else ""
    how = {
        "h264": [
            "-c:v",
            "libx264",
            "-profile:v",
            "high",
            "-x264-params",
            f"repeat-headers=1:scenecut=0:sliced-threads=0:slices={slices}{hrd}",
        ],
        "hevc": ["-c:v", "libx265", "-x265-params", f"repeat-headers=1:scenecut=0:slices={slices}:min-cu-size={block}:log-level=error"],
    }[codec]
    words = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS)]
    words += ["-i", "-", "-vf", "scale=out_color_matrix=bt709:out_range=tv", "-pix_fmt", "yuv420p", *how]
    words += ["-preset", "ultrafast", "-tune", "zerolatency", "-g", str(key), "-bf", "0"]
    words += ["-b:v", rate, "-maxrate", rate, "-bufsize", buffer, "-f", codec, str(path)]
    encoder = subprocess.Popen(words, stdin=subprocess.PIPE)
    assert encoder.stdin
    for picture in _pictures(count, moving, black):
        encoder.stdin.write(picture)
    encoder.stdin.close()
    if encoder.wait():
        raise RuntimeError(f"ffmpeg could not make {path.name}")
    return path


def units(data):
    """[(type, start, end), ...] of an H.264 stream."""
    out, at = [], data.find(b"\0\0\1")
    while at >= 0:
        following = data.find(b"\0\0\1", at + 3)
        end = len(data) if following < 0 else following
        out.append((data[at + 3] & 31, at, end))
        at = following
    return out


def stripped(path, to):
    """The same stream without its filler units, as a sender does well to send it."""
    data = pathlib.Path(path).read_bytes()
    pathlib.Path(to).write_bytes(b"".join(data[start:end] for kind, start, end in units(data) if kind != 12))
    return pathlib.Path(to)


def pictures_of(data):
    """The stream of each picture, with all its slices and what stands before them."""
    out, start, sliced = [], 0, False
    for kind, at, _ in units(data):
        slice_ = kind in (1, 5)
        if sliced and ((slice_ and data[at + 4] & 0x80) or 6 <= kind <= 9):  # first_mb_in_slice is 0
            begin = at - 1 if data[at - 1] == 0 else at
            out.append(data[start:begin])
            start, sliced = begin, False
        sliced |= slice_
    return [*out, data[start:]]


def without_slice(picture, number):
    """The picture's stream with one of its slices missing."""
    slices = [(start, end) for kind, start, end in units(picture) if kind in (1, 5)]
    start, end = slices[number]
    return picture[:start] + picture[end:]
