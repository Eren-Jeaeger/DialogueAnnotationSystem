"""Dark theme guard: token values and contrast, parsed straight from style.css (no server)."""
import re
from pathlib import Path

CSS = (Path(__file__).resolve().parents[2] / "static" / "style.css").read_text(encoding="utf-8")
ROOT = re.search(r":root\s*\{(.*?)\n\}", CSS, re.S).group(1)
VARS = dict(re.findall(r"(--[\w-]+)\s*:\s*([^;]+);", ROOT))


def luminance(name):
    h = VARS[name].strip().lstrip("#")
    r, g, b = (int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))
    lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in (r, g, b)]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def contrast(a, b):
    hi, lo = sorted((luminance(a), luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def test_color_scheme_is_dark():
    assert re.search(r"color-scheme:\s*dark", ROOT)


def test_bg_is_very_dark():
    assert luminance("--bg") < 0.05


def test_text_is_readable_on_every_surface():
    for fg in ("--text", "--text-muted"):
        for bg in ("--bg", "--surface", "--surface-2"):
            assert contrast(fg, bg) >= 4.5, (fg, bg, contrast(fg, bg))


def test_class_colours_are_visible_on_surface():
    for fg in ("--c-faithful", "--c-halluc", "--c-uncertain", "--unlabelled"):
        assert contrast(fg, "--surface") >= 3.0, (fg, contrast(fg, "--surface"))


def test_no_backdrop_filter():
    assert "backdrop-filter" not in CSS
