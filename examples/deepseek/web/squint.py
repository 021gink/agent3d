"""Squint test: grayscale + blur + 4-level posterize. If the focal point survives this, the value plan holds."""
import sys
from PIL import Image, ImageFilter

for src in sys.argv[1:]:
    im = Image.open(src).convert("L").filter(ImageFilter.GaussianBlur(6))
    im = im.point(lambda v: 0 if v < 40 else 85 if v < 110 else 170 if v < 190 else 255)
    im.save(src.replace(".png", "_squint.png"))
    print(src, "->", src.replace(".png", "_squint.png"))
