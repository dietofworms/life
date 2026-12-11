"""Build the Life icon set from source/kraft-reference.png.

Clean-up: cut the wrapped tile out of the rust background (and its baked-in shadow) with a
rounded-square mask set just inside the tile edge, place it on Apple's 1024 grid (824 px tile),
add a soft macOS-style drop shadow, then export .icns, favicon and touch-icon sizes.

Run:  uv run python assets/build_icon.py
"""

from pathlib import Path
import subprocess

import AppKit
from Foundation import NSMakeRect

HERE = Path(__file__).parent
SRC = HERE / "source" / "kraft-reference.png"

# Tile geometry measured in the 2048 px source
TILE_X, TILE_Y, TILE_SIZE, TILE_RADIUS = 451, 447, 1146, 258
INSET = 5  # px trimmed off every edge so no rust fringe survives

S, GRID_INSET = 1024, 100  # Apple icon grid: 824 px tile centred in 1024


def build_master(out: Path) -> None:
    src = AppKit.NSBitmapImageRep.imageRepWithContentsOfFile_(str(SRC))
    sw, sh = src.pixelsWide(), src.pixelsHigh()
    src.setSize_((sw, sh))  # draw in pixel units regardless of the file's DPI

    rep = AppKit.NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(
        None, S, S, 8, 4, True, False, AppKit.NSDeviceRGBColorSpace, 0, 0)
    ctx = AppKit.NSGraphicsContext.graphicsContextWithBitmapImageRep_(rep)
    ctx.setImageInterpolation_(AppKit.NSImageInterpolationHigh)
    AppKit.NSGraphicsContext.saveGraphicsState()
    AppKit.NSGraphicsContext.setCurrentContext_(ctx)

    tile_px = S - 2 * GRID_INSET
    scale = tile_px / (TILE_SIZE - 2 * INSET)
    dest = NSMakeRect(GRID_INSET, GRID_INSET, tile_px, tile_px)
    radius = (TILE_RADIUS - INSET) * scale
    path = AppKit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(dest, radius, radius)

    # soft drop shadow, as on macOS app icons
    shadow = AppKit.NSShadow.alloc().init()
    shadow.setShadowOffset_((0, -12))
    shadow.setShadowBlurRadius_(30)
    shadow.setShadowColor_(AppKit.NSColor.colorWithCalibratedWhite_alpha_(0, 0.30))
    AppKit.NSGraphicsContext.saveGraphicsState()
    shadow.set()
    AppKit.NSColor.colorWithSRGBRed_green_blue_alpha_(0.78, 0.62, 0.44, 1).setFill()
    path.fill()
    AppKit.NSGraphicsContext.restoreGraphicsState()

    # the tile itself, clipped to the rounded square
    AppKit.NSGraphicsContext.saveGraphicsState()
    path.addClip()
    from_rect = NSMakeRect(TILE_X + INSET, sh - (TILE_Y + TILE_SIZE - INSET), TILE_SIZE - 2 * INSET, TILE_SIZE - 2 * INSET)
    src.drawInRect_fromRect_operation_fraction_respectFlipped_hints_(dest, from_rect, AppKit.NSCompositingOperationSourceOver, 1.0, False, None)
    AppKit.NSGraphicsContext.restoreGraphicsState()

    AppKit.NSGraphicsContext.restoreGraphicsState()
    rep.representationUsingType_properties_(AppKit.NSBitmapImageFileTypePNG, {}).writeToFile_atomically_(str(out), True)


def sips(src: Path, px: int, out: Path) -> None:
    subprocess.run(["sips", "-z", str(px), str(px), str(src), "--out", str(out)], check=True, capture_output=True)


def main() -> None:
    master = HERE / "life-icon-1024.png"
    build_master(master)
    iconset = HERE / "Life.iconset"
    iconset.mkdir(exist_ok=True)
    for size in (16, 32, 128, 256, 512):
        sips(master, size, iconset / f"icon_{size}x{size}.png")
        sips(master, size * 2, iconset / f"icon_{size}x{size}@2x.png")
    subprocess.run(["iconutil", "-c", "icns", str(iconset), "-o", str(HERE / "Life.icns")], check=True)
    subprocess.run(["rm", "-rf", str(iconset)], check=True)
    sips(master, 180, HERE / "life-icon-180.png")
    sips(master, 64, HERE / "favicon-64.png")
    print("wrote", ", ".join(sorted(p.name for p in HERE.iterdir() if p.suffix in (".png", ".icns"))))


if __name__ == "__main__":
    main()
