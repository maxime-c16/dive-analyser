"""Generated artwork for the club emails.

Email clients cannot overlap, rotate or set display type, so each email's
pictures are composed here into JPEGs. There is one visual language (the pool,
in the app's colours) and three panel layouts drawn from the same parts.

- ``hero``: headline, up to three plongeons fanned out, a row of numbers.
- ``feature``: one plongeon beside a badge and two lines of display type.
- ``row``: up to three plongeons side by side, each with a caption.

Pure Pillow with one bundled font (Anton, SIL OFL). Every panel returns None
on failure and the email falls back to its words.
"""
import io
import logging
import math
import random
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Optional, Sequence

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont, ImageOps

logger = logging.getLogger(__name__)

_FONT = Path(__file__).resolve().parent.parent / "assets" / "fonts" / "Anton-Regular.ttf"
_EMOJI = Path(__file__).resolve().parent.parent / "assets" / "emoji"
W = 1120  # shown at 560 px: 2x for sharp phones
RGB = tuple[int, int, int]


@dataclass(frozen=True)
class Style:
    body: RGB        # the email's own background
    top: RGB         # panel gradient
    bottom: RGB
    ink: RGB         # display type, badges
    soft: RGB        # small labels
    accent: RGB      # kickers, code tags, the one highlighted number
    on_accent: RGB
    frame: RGB       # photo border


# The pool, in the app's colours: teal water over its near-black, tile joints,
# a lane rope, and the app's accent lifted a little so it reads on water.
STYLE = Style(body=(12, 16, 18), top=(22, 128, 122), bottom=(7, 58, 62), ink=(255, 255, 255),
              soft=(190, 226, 220), accent=(126, 240, 216), on_accent=(4, 29, 24), frame=(255, 255, 255))
FRAME_WIDTH, RADIUS, TAG_RADIUS, GHOST_ALPHA = 9, 20, 10, 80

Card = tuple[bytes, str, Optional[str]]  # photo, tag (code or caption), badge


@lru_cache(maxsize=48)
def _font(size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(_FONT), size)


def _jpeg(image: Image.Image, quality: int = 78) -> bytes:
    out = io.BytesIO()
    image.convert("RGB").save(out, "JPEG", quality=quality, optimize=True, progressive=True)
    return out.getvalue()


def _gradient(size: tuple[int, int], top: RGB, bottom: RGB) -> Image.Image:
    width, height = size
    column = Image.new("RGB", (1, height))
    for y in range(height):
        t = y / max(1, height - 1)
        column.putpixel((0, y), tuple(round(a + (b - a) * t) for a, b in zip(top, bottom)))
    return column.resize(size).convert("RGBA")


def _glow(image: Image.Image, centre, radius: int, colour: RGB, alpha: int) -> Image.Image:
    layer = Image.new("RGBA", image.size, (0, 0, 0, 0))
    x, y = centre
    ImageDraw.Draw(layer).ellipse([x - radius, y - radius, x + radius, y + radius], fill=(*colour, alpha))
    return Image.alpha_composite(image, layer.filter(ImageFilter.GaussianBlur(radius // 2)))


def _grain(image: Image.Image, amount: float = 0.2) -> Image.Image:
    base = image.convert("RGB")
    noise = Image.effect_noise(image.size, 38).convert("RGB")
    return Image.blend(base, ImageChops.overlay(base, noise), amount).convert("RGBA")


def _backdrop(style: Style, height: int, focus, spot: int, seed: int) -> Image.Image:
    """The panel's ground: tiled water with light dancing on it, brighter behind the photos."""
    rng = random.Random(seed)
    image = _gradient((W, height), style.top, style.bottom)
    tiles = Image.new("RGBA", image.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(tiles)
    for x in range(0, W, 70):
        draw.line([(x, 0), (x, height)], fill=(255, 255, 255, 34), width=2)
    for y in range(0, height, 70):
        draw.line([(0, y), (W, y)], fill=(255, 255, 255, 34), width=2)
    image = Image.alpha_composite(image, tiles)
    water = Image.new("RGBA", image.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(water)
    for _ in range(max(5, height // 130)):
        y0, amp, period, phase = rng.randint(0, height), rng.randint(16, 44), rng.randint(170, 360), rng.random() * 6
        draw.line([(x, y0 + amp * math.sin(x / period * 6.283 + phase) + x * 0.06) for x in range(-20, W + 40, 20)],
                  fill=(255, 255, 255, rng.randint(26, 58)), width=rng.randint(6, 16), joint="curve")
    image = Image.alpha_composite(image, water.filter(ImageFilter.GaussianBlur(7)))
    return _glow(image, focus, spot, style.accent, 80)


def _ghost(image: Image.Image, style: Style, text: str, centre, size: int) -> Image.Image:
    """Huge outlined type behind the photos."""
    if not text:
        return image
    layer = Image.new("RGBA", image.size, (0, 0, 0, 0))
    ImageDraw.Draw(layer).text(centre, text, font=_font(size), anchor="mm", fill=(0, 0, 0, 0),
                               stroke_width=7, stroke_fill=(*style.ink, GHOST_ALPHA))
    return Image.alpha_composite(image, layer)


def _tracked(draw: ImageDraw.ImageDraw, xy, text: str, font, fill, tracking: int = 0, anchor: str = "l") -> int:
    """Letter-spaced text; returns its width. ``anchor``: l, m or r of ``xy``."""
    widths = [draw.textlength(char, font=font) for char in text]
    total = int(sum(widths) + tracking * max(0, len(text) - 1))
    x, y = xy
    x -= {"l": 0, "m": total // 2, "r": total}[anchor]
    for char, width in zip(text, widths):
        draw.text((x, y), char, font=font, fill=fill)
        x += width + tracking
    return total


def _fit(draw: ImageDraw.ImageDraw, text: str, max_width: int, size: int, floor: int = 40) -> ImageFont.FreeTypeFont:
    while size > floor and draw.textlength(text, font=_font(size)) > max_width:
        size -= 6
    return _font(size)


def _tag(text: str, size: int, ink: RGB, paper: RGB, radius: int, pad=(22, 9)) -> Image.Image:
    font = _font(size)
    left, top, right, bottom = ImageDraw.Draw(Image.new("RGBA", (4, 4))).textbbox((0, 0), text, font=font)
    tag = Image.new("RGBA", (right - left + pad[0] * 2, bottom - top + pad[1] * 2), (0, 0, 0, 0))
    draw = ImageDraw.Draw(tag)
    draw.rounded_rectangle([0, 0, tag.width - 1, tag.height - 1], radius=radius, fill=(*paper, 255))
    draw.text((pad[0] - left, pad[1] - top), text, font=font, fill=ink)
    return tag


def _badge(style: Style, text: str, size: int) -> Image.Image:
    """Badges are the ink colour, everywhere."""
    return _tag(text, size, style.bottom, style.ink, TAG_RADIUS)


def _code(style: Style, text: str, size: int) -> Image.Image:
    """Codes and captions are the accent colour, everywhere."""
    return _tag(text, size, style.on_accent, style.accent, TAG_RADIUS)


def _print(style: Style, photo: bytes, tag: str, badge: Optional[str], size: tuple[int, int], tag_size: int,
           tag_right: bool = False) -> Image.Image:
    """A plongeon, the same way in every panel: framed photo, tag at the bottom, badge top right."""
    margin = 40
    width, height = size
    picture = ImageOps.fit(Image.open(io.BytesIO(photo)).convert("RGB"), size, Image.LANCZOS).convert("RGBA")
    mask = Image.new("L", size, 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, width - 1, height - 1], radius=RADIUS, fill=255)
    picture.putalpha(mask)
    half = FRAME_WIDTH // 2
    ImageDraw.Draw(picture).rounded_rectangle([half, half, width - 1 - half, height - 1 - half], radius=RADIUS,
                                              outline=(*style.frame, 255), width=FRAME_WIDTH)
    canvas = Image.new("RGBA", (width + margin * 2, height + margin * 2), (0, 0, 0, 0))
    canvas.alpha_composite(picture, (margin, margin))
    if tag:
        label = _code(style, tag, tag_size).rotate(-4, resample=Image.BICUBIC, expand=True)
        x = canvas.width - label.width - margin + 20 if tag_right else margin - 20
        canvas.alpha_composite(label, (x, margin + height - label.height + 10))
    if badge:
        sticker = _badge(style, badge, int(tag_size * 0.74)).rotate(8, resample=Image.BICUBIC, expand=True)
        canvas.alpha_composite(sticker, (canvas.width - sticker.width - 4, margin - 18))
    return canvas


def _place(image: Image.Image, style: Style, layer: Image.Image, centre, angle: float) -> Image.Image:
    turned = layer.rotate(angle, resample=Image.BICUBIC, expand=True)
    corner = (int(centre[0] - turned.width / 2), int(centre[1] - turned.height / 2))
    under = Image.new("RGBA", image.size, (0, 0, 0, 0))
    shade = Image.new("RGBA", turned.size, (0, 6, 16, 0))
    shade.putalpha(turned.getchannel("A").point(lambda value: value * 165 // 255))
    under.paste(shade, (corner[0] + 12, corner[1] + 30))
    image = Image.alpha_composite(image, under.filter(ImageFilter.GaussianBlur(20)))
    image.alpha_composite(turned, corner)
    return image


def _rule(image: Image.Image, style: Style, y: int) -> None:
    """The divider: a lane rope."""
    draw = ImageDraw.Draw(image)
    draw.line([(56, y), (W - 56, y)], fill=(*style.on_accent, 255), width=4)
    for index, x in enumerate(range(60, W - 100, 52)):
        draw.rounded_rectangle([x, y - 12, x + 44, y + 12], radius=9, fill=style.accent if index % 2 else style.ink)


def _png(image: Image.Image) -> bytes:
    out = io.BytesIO()
    image.save(out, "PNG", optimize=True)
    return out.getvalue()


def _shape(size: tuple[int, int], fill: Optional[RGB], outline: Optional[RGB], width: int = 6) -> Image.Image:
    """A crisp capsule on a transparent ground (drawn large, scaled down)."""
    big = Image.new("RGBA", (size[0] * 3, size[1] * 3), (0, 0, 0, 0))
    ImageDraw.Draw(big).rounded_rectangle(
        [0, 0, big.width - 1, big.height - 1], radius=big.height // 2,
        fill=(*fill, 255) if fill else None, outline=(*outline, 255) if outline else None, width=width * 3)
    return big.resize(size, Image.LANCZOS)


def _arrow(draw: ImageDraw.ImageDraw, x: int, y: int, size: int, colour: RGB) -> None:
    draw.line([(x, y), (x + size, y)], fill=colour, width=7)
    draw.line([(x + size - size // 2, y - size // 2), (x + size, y), (x + size - size // 2, y + size // 2)],
              fill=colour, width=7, joint="curve")


def button(style: Style, text: str, primary: bool = True) -> Optional[tuple[bytes, int, int]]:
    """A full-width button as a picture (PNG bytes, shown width, shown height).

    Buttons and pills are pictures because some mail apps recolour HTML
    backgrounds and text in dark mode; a picture stays as drawn.
    """
    try:
        size = (W, 164 if primary else 140)
        image = _shape(size, style.accent if primary else None, style.accent if primary else style.ink)
        draw = ImageDraw.Draw(image)
        ink = style.on_accent if primary else style.ink
        font = _fit(draw, text, W - 260, 76 if primary else 62)
        width = draw.textlength(text, font=font)
        x = (W - width - 70) // 2
        draw.text((x, size[1] // 2 - 3), text, font=font, fill=ink, anchor="lm")
        _arrow(draw, int(x + width + 28), size[1] // 2, 46, ink)
        return _png(image), size[0] // 2, size[1] // 2
    except Exception:
        logger.exception("email button artwork failed")
        return None


@lru_cache(maxsize=64)
def _emoji(char: str) -> Optional[Image.Image]:
    """A bundled Twemoji picture for this emoji, if there is one."""
    points = [f"{ord(c):x}" for c in char]
    if "200d" not in points:
        points = [p for p in points if p != "fe0f"]
    path = _EMOJI / f"{'-'.join(points)}.png"
    return Image.open(path).convert("RGBA") if path.is_file() else None


def split_emoji(text: str) -> tuple[Optional[Image.Image], str]:
    """"✨ Propre" -> (picture of ✨, "Propre"); text without a known leading emoji is kept whole."""
    head, _, rest = text.partition(" ")
    picture = _emoji(head) if rest else None
    return (picture, rest) if picture is not None else (None, text)


def pill(style: Style, text: str, filled: bool = False) -> Optional[tuple[bytes, int, int]]:
    """A one-tap answer as a picture (PNG bytes, shown width, shown height). A leading emoji is drawn too."""
    try:
        picture, words = split_emoji(text)
        font = _font(42)
        width = int(ImageDraw.Draw(Image.new("RGBA", (4, 4))).textlength(words, font=font))
        icon = 50 if picture is not None else 0
        gap = 16 if picture is not None else 0
        inner = icon + gap + width
        size = (inner + 84 + (inner + 84) % 2, 92)
        image = _shape(size, style.accent if filled else None, style.accent if filled else style.ink, width=5)
        x = (size[0] - inner) // 2
        if picture is not None:
            image.alpha_composite(picture.resize((icon, icon), Image.LANCZOS), (x, (size[1] - icon) // 2))
        ImageDraw.Draw(image).text((x + icon + gap, size[1] // 2 - 2), words, font=font, anchor="lm",
                                   fill=style.on_accent if filled else style.ink)
        return _png(image), size[0] // 2, size[1] // 2
    except Exception:
        logger.exception("email pill artwork failed")
        return None


def _finish(image: Image.Image) -> bytes:
    return _jpeg(_grain(image, 0.16))


_FAN = {
    1: [(560, 0, -4)],
    2: [(400, 14, -9), (720, 0, 7)],
    3: [(292, 38, -13), (828, 34, 12), (560, 0, -2)],
}


def hero(
    style: Style, *, kicker: str, headline: Sequence[str], cards: Sequence[Card] = (), ghost: str = "",
    stats: Sequence[tuple[object, str]] = (), seed: int = 0,
) -> Optional[bytes]:
    """Headline, the cards fanned out (best one last, it lands on top), then the numbers."""
    try:
        shown = list(cards[:3])
        fan_top, fan_height = 520, 740
        height = fan_top + (fan_height if shown else 0) + (250 if stats else 40)
        image = _backdrop(style, height, (560, fan_top + 370 if shown else 300), 430, seed)
        draw = ImageDraw.Draw(image)
        _tracked(draw, (64, 66), kicker, _font(40), style.accent, tracking=7)
        y = 130
        for line in headline[:2]:
            font = _fit(draw, line, W - 128, 164)
            draw.text((60, y), line, font=font, fill=style.ink)
            y += int(font.size * 1.13)  # room for an accent on the next line (BOÎTE)
        if shown:
            image = _ghost(image, style, ghost, (560, fan_top + 400), 800)
            for (photo, tag, badge), (cx, dy, angle) in zip(shown, _FAN[len(shown)]):
                # A card leaning right keeps its tag on the outside, clear of the card over it.
                card = _print(style, photo, tag, badge, (372, 590), 54, tag_right=angle > 0)
                image = _place(image, style, card, (cx, fan_top + 370 + dy), angle)
        if stats:
            top = height - 250
            _rule(image, style, top + 14)
            draw = ImageDraw.Draw(image)
            cell = (W - 80) / len(stats)
            for index, (value, label) in enumerate(stats):
                cx = int(40 + cell * (index + 0.5))
                last = index == len(stats) - 1
                draw.text((cx, top + 116), str(value), font=_font(140), anchor="mm",
                          fill=style.accent if last else style.ink)
                _tracked(draw, (cx, top + 190), label, _font(30), style.soft, tracking=5, anchor="m")
        return _finish(image)
    except Exception:
        logger.exception("email hero artwork failed")
        return None


def feature(
    style: Style, *, badge: str, big: str, small: str = "", photo: Optional[bytes] = None, tag: str = "",
    ghost: str = "", seed: int = 0,
) -> Optional[bytes]:
    """One plongeon on the left; a badge and two lines of display type on the right."""
    try:
        height = 620
        centre = (290, 310)
        image = _backdrop(style, height, centre if photo else (W - 240, 310), 212, seed)
        if photo:
            image = _ghost(image, style, ghost, (centre[0], centre[1] + 10), 560)
            image = _place(image, style, _print(style, photo, tag, None, (300, 470), 46), centre, -5)
        left = 520 if photo else 66
        room = W - left - 56
        label = _badge(style, badge, 44).rotate(-3, resample=Image.BICUBIC, expand=True)
        image.alpha_composite(label, (left - 4, 96))
        draw = ImageDraw.Draw(image)
        font = _fit(draw, big, room, 216, floor=84)
        draw.text((left, 186), big, font=font, fill=style.ink)
        bottom = draw.textbbox((left, 186), big, font=font)[3]
        if small:
            draw.text((left + 2, bottom + 28), small, font=_fit(draw, small, room, 76), fill=style.accent)
        return _finish(image)
    except Exception:
        logger.exception("email feature artwork failed")
        return None


_ROW = {1: ((520, 560), 60), 2: ((440, 580), 54), 3: ((312, 470), 40)}


def row(style: Style, *, kicker: str, cards: Sequence[Card], headline: str = "", seed: int = 0) -> Optional[bytes]:
    """Up to three plongeons side by side under a kicker (and an optional headline)."""
    try:
        shown = list(cards[:3])
        if not shown:
            return None
        (width, tall), tag_size = _ROW[len(shown)]
        top = 150 + (150 if headline else 0)
        height = top + tall + 90
        image = _backdrop(style, height, (560, top + tall // 2), 330, seed)
        draw = ImageDraw.Draw(image)
        _tracked(draw, (64, 60), kicker, _font(40), style.accent, tracking=7)
        if headline:
            draw.text((60, 122), headline, font=_fit(draw, headline, W - 128, 132), fill=style.ink)
        gap = 36
        x = (W - (len(shown) * width + (len(shown) - 1) * gap)) // 2 + width // 2
        for index, (photo, tag, badge) in enumerate(shown):
            angle = (-2.5, 2, -1.5)[index]
            image = _place(image, style, _print(style, photo, tag, badge, (width, tall), tag_size),
                           (x, top + tall // 2 + (12 if index % 2 else 0)), angle)
            x += width + gap
        return _finish(image)
    except Exception:
        logger.exception("email row artwork failed")
        return None
