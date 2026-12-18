#!/usr/bin/env python3
"""Build assets/icon.png (the app's icon: the page's home screen icon) and assets/favicon.png (its tab icon) from a square picture.

Usage: python3 scripts/make_icon.py SOURCE_IMAGE

Shape: macOS 26+ masks bundled app icons itself (HIG: "provide square layers so the system can apply rounded corners"), but this app sets its dock icon at runtime, which macOS shows as-is, so the shape is drawn here, following Apple's macOS icon template: a 1024x1024 canvas holding an 824x824 rounded rectangle (100 px margin) with corner radius 185.4 and Apple's continuous ("squircle") corner curve, plus a soft drop shadow.
"""
import sys
from pathlib import Path

import io

from PIL import Image, ImageCms, ImageDraw, ImageFilter

OUT = Path(__file__).resolve().parent.parent / "assets" / "icon.png"
TAB = OUT.with_name("favicon.png")  # the page's tab icon: the shape alone (no margin or shadow: at 16 px every pixel counts), TAB_PX square
TAB_PX = 64
CANVAS, BODY, RADIUS = 1024, 824, 185.4  # Apple macOS icon template
SS = 4                                   # supersampling for smooth edges

# Apple's continuous-corner rounded rectangle (as in UIBezierPath / the icon template): one corner, as offsets in units of the radius from the corner along the two edges. Each entry is a cubic segment (control 1, control 2, end), starting from (1.52866483, 0).
CORNER = [
    ((1.08849323, 0), (0.86840689, 0.02355241), (0.66993427, 0.06549600)),
    ((0.63149399, 0.07491100), (0.63149399, 0.07491100), (0.63149399, 0.07491100)),  # short line
    ((0.37282392, 0.16905899), (0.16905899, 0.37282392), (0.07491100, 0.63149399)),
    ((0.06549600, 0.66993427), (0.06549600, 0.66993427), (0.06549600, 0.66993427)),  # short line
    ((0.02355241, 0.86840689), (0, 1.08849323), (0, 1.52866483)),
]


def cubic(p0, p1, p2, p3, n=24):
    return [tuple((1 - t) ** 3 * a + 3 * (1 - t) ** 2 * t * b + 3 * (1 - t) * t * t * c + t ** 3 * d
                  for a, b, c, d in zip(p0, p1, p2, p3))
            for t in (i / n for i in range(1, n + 1))]


def continuous_rounded_rect(size, r):
    """Outline points of the shape in a size x size box, clockwise from the top edge."""
    pts = []
    # corners: (corner point, direction along the top/bottom edge, direction along the side)
    for (cx, cy), (ex, ey), (sx, sy) in [((size, 0), (-1, 0), (0, 1)), ((size, size), (0, -1), (-1, 0)),
                                         ((0, size), (1, 0), (0, -1)), ((0, 0), (0, 1), (1, 0))]:
        def at(u, v):
            return (cx + (ex * u + sx * v) * r, cy + (ey * u + sy * v) * r)
        cur = at(1.52866483, 0)
        pts.append(cur)
        for c1, c2, end in CORNER:
            seg = cubic(cur, at(*c1), at(*c2), at(*end))
            pts += seg
            cur = seg[-1]
    return pts


def mask(size, r):
    m = Image.new("L", (size * SS, size * SS), 0)
    ImageDraw.Draw(m).polygon(continuous_rounded_rect(size * SS, r * SS), fill=255)
    return m.resize((size, size), Image.LANCZOS)


def srgb(im):
    """The picture's colors in sRGB. A source tagged with another profile (iPhone / Mac pictures are Display P3) would look washed out if its values were read as sRGB; Tk's PhotoImage ignores profiles."""
    icc = im.info.get("icc_profile")
    im = im.convert("RGB")
    if icc:
        im = ImageCms.profileToProfile(im, ImageCms.ImageCmsProfile(io.BytesIO(icc)),
                                       ImageCms.createProfile("sRGB"), outputMode="RGB")
    return im


def main(src):
    im = srgb(Image.open(src))
    side = min(im.size)  # center square
    im = im.crop(((im.width - side) // 2, (im.height - side) // 2,
                  (im.width + side) // 2, (im.height + side) // 2))
    art = im.resize((BODY, BODY), Image.LANCZOS)

    m = mask(BODY, RADIUS)
    off = (CANVAS - BODY) // 2
    icon = Image.new("RGBA", (CANVAS, CANVAS), (0, 0, 0, 0))
    shadow = Image.new("L", (CANVAS, CANVAS), 0)
    shadow.paste(m.point(lambda v: v * 0.35), (off, off + 10))
    icon.paste((0, 0, 0, 255), (0, 0), shadow.filter(ImageFilter.GaussianBlur(14)))
    icon.paste(art, (off, off), m)
    icon.save(OUT, icc_profile=ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes())
    # (the picture and its shape made at the tab's size, each by itself: resizing the masked RGBA picture mixed the transparent pixels' black into the edge, a gray fringe)
    small = im.resize((TAB_PX, TAB_PX), Image.LANCZOS).convert("RGBA")
    shape = mask(TAB_PX, RADIUS * TAB_PX / BODY)
    for flip in (Image.FLIP_LEFT_RIGHT, Image.FLIP_TOP_BOTTOM):  # the four corners alike (the polygon's edge pixels fall a little differently on each side, which shows at this size)
        shape = Image.blend(shape, shape.transpose(flip), 0.5)
    small.putalpha(shape.point(lambda v: 0 if v < 8 else 255 if v > 247 else v))  # (the resize's ringing: specks outside, pinholes inside)
    small.save(TAB, optimize=True)
    print(f"wrote {OUT} ({CANVAS}x{CANVAS}, shape {BODY}x{BODY} r={RADIUS}, source {side}px)")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(sys.argv[1])
