"""Contract v8: colour zones. Parses style.css tokens (both themes) and guideline.html; no browser."""
import colorsys
import itertools
import math
import re

import pytest

from conftest import IF

pytestmark = pytest.mark.integration

THEMES = ["dark", "light"]
ZONES = ["source", "user", "bot", "reply"]
# contract: ~170-185 / 210-225 / 260-285; +-5 slack
HUE_RANGES = {"--z-source": (165, 190), "--z-user": (205, 230), "--z-reply": (255, 290)}
ACCENTS = ["--z-source", "--z-user", "--z-reply", "--c-faithful", "--c-halluc", "--c-uncertain"]
REQUIRED = ["--z-source", "--z-source-bg", "--z-user", "--z-user-bg", "--z-bot", "--z-bot-bg",
            "--z-reply", "--z-reply-bg", "--c-faithful-bg", "--c-halluc-bg", "--c-uncertain-bg"]
TINTS = [f"--z-{z}-bg" for z in ZONES] + ["--c-faithful-bg", "--c-halluc-bg", "--c-uncertain-bg"]
LABEL_BG = {"faithful": "--c-faithful-bg", "hallucination": "--c-halluc-bg", "uncertain": "--c-uncertain-bg"}
SECTIONS = ["g-intro", "g-labels", "g-decide", "g-unsupported", "g-faithful-risky", "g-halluc-harmless", "g-comment"]


# ---------- helpers ----------
def staticText(name):
    return (IF / "static" / name).read_text(encoding="utf-8")


def stripCss():
    return re.sub(r"/\*.*?\*/", "", staticText("style.css"), flags=re.S)


def tokens(theme):
    css = stripCss()
    pairs = lambda body: dict(re.findall(r"(--[\w-]+)\s*:\s*([^;]+);", body))
    dark = pairs(re.search(r":root\s*\{([^{}]*)\}", css).group(1))
    if theme == "dark":
        return dark
    return {**dark, **pairs(re.search(r':root\[data-theme="light"\]\s*\{([^{}]*)\}', css).group(1))}


def resolve(t, name, depth=0):
    """Token value with var(--x) references followed."""
    v = t[name].strip()
    m = re.fullmatch(r"var\((--[\w-]+)\)", v)
    return resolve(t, m.group(1), depth + 1) if m and depth < 8 else v


def parseColour(v):
    """-> (r, g, b, a) with r,g,b in 0..255."""
    v = v.strip().lower()
    if v.startswith("#"):
        h = v[1:]
        if len(h) in (3, 4):
            h = "".join(c * 2 for c in h)
        a = int(h[6:8], 16) / 255 if len(h) == 8 else 1.0
        return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), a)
    m = re.fullmatch(r"rgba?\(([^)]*)\)", v)
    assert m, f"unsupported colour value: {v!r}"
    p = [x.strip() for x in re.split(r"[,\s/]+", m.group(1).strip()) if x.strip()]
    ch = [float(x[:-1]) * 2.55 if x.endswith("%") else float(x) for x in p[:3]]
    a = (float(p[3][:-1]) / 100 if p[3].endswith("%") else float(p[3])) if len(p) > 3 else 1.0
    return (*ch, a)


def colour(t, name):
    """Opaque (r, g, b); translucent values are composited over --surface."""
    r, g, b, a = parseColour(resolve(t, name))
    if a < 1:
        sr, sg, sb, _ = parseColour(resolve(t, "--surface"))
        r, g, b = (c * a + s * (1 - a) for c, s in zip((r, g, b), (sr, sg, sb)))
    return (r, g, b)


def lum(c):
    lin = [x / 255 / 12.92 if x / 255 <= 0.03928 else ((x / 255 + 0.055) / 1.055) ** 2.4 for x in c]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def ratio(a, b):
    hi, lo = sorted((lum(a), lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def lab(c):
    lin = [x / 255 / 12.92 if x / 255 <= 0.04045 else ((x / 255 + 0.055) / 1.055) ** 2.4 for x in c]
    r, g, b = lin
    X = (0.4124564 * r + 0.3575761 * g + 0.1804375 * b) / 0.95047
    Y = 0.2126729 * r + 0.7151522 * g + 0.0721750 * b
    Z = (0.0193339 * r + 0.1191920 * g + 0.9503041 * b) / 1.08883
    f = lambda v: v ** (1 / 3) if v > 216 / 24389 else (24389 / 27 * v + 16) / 116
    fx, fy, fz = f(X), f(Y), f(Z)
    return (116 * fy - 16, 500 * (fx - fy), 200 * (fy - fz))


def deltaE(a, b):
    return math.dist(lab(a), lab(b))


def hsl(c):
    h, l, s = colorsys.rgb_to_hls(*(x / 255 for x in c))
    return h * 360, s * 100, l * 100


def hueDist(a, b):
    d = abs(a - b) % 360
    return min(d, 360 - d)


def cssRules():
    return [(s.strip(), body) for s, body in re.findall(r"([^{}@]+)\{([^{}]*)\}", stripCss())]


def rulesFor(pattern, tokenPrefix):
    """CSS rules whose selector matches `pattern` and whose body uses var(tokenPrefix...)."""
    return [(s, b) for s, b in cssRules() if re.search(pattern, s) and re.search(rf"var\({tokenPrefix}", b)]


USER_BUBBLE = r"\.turn\.user\s+\.bubble|\.bubble\.user|\.user\s+\.bubble"
BOT_BUBBLE = r"\.turn\.bot\s+\.bubble|\.bubble\.bot|\.bot\s+\.bubble"
SOURCE = r"(^|[\s,>])\.source\b"


# ---------- tokens exist ----------
@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("name", REQUIRED)
def test_required_zone_token_is_defined(theme, name):
    assert name in tokens(theme), f"{theme}: {name} missing"


# ---------- hue and saturation ----------
@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("name", list(HUE_RANGES))
def test_zone_accent_hue_is_in_its_family(theme, name):
    h = hsl(colour(tokens(theme), name))[0]
    lo, hi = HUE_RANGES[name]
    assert lo <= h <= hi, f"{theme}: {name} hue {h:.0f} outside {lo}-{hi}"


@pytest.mark.parametrize("theme", THEMES)
def test_accent_hues_are_at_least_25_degrees_apart_pairwise(theme):
    t = tokens(theme)
    hues = {n: hsl(colour(t, n))[0] for n in ACCENTS}
    bad = [(a, b, round(hueDist(hues[a], hues[b]))) for a, b in itertools.combinations(ACCENTS, 2)
           if hueDist(hues[a], hues[b]) < 25]
    assert not bad, f"{theme}: hue distance < 25: {bad}"


@pytest.mark.parametrize("theme", THEMES)
def test_bot_accent_is_a_neutral_slate(theme):
    s = hsl(colour(tokens(theme), "--z-bot"))[1]
    assert s <= 20, f"{theme}: --z-bot saturation {s:.0f}% > 20%"


# ---------- tints are visible ----------
@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("name", TINTS)
def test_tint_differs_from_surface_by_delta_e_6(theme, name):
    t = tokens(theme)
    d = deltaE(colour(t, name), colour(t, "--surface"))
    assert d >= 6, f"{theme}: {name} vs --surface dE {d:.1f}"


@pytest.mark.parametrize("theme", THEMES)
def test_zone_backgrounds_differ_pairwise_by_delta_e_6(theme):
    t = tokens(theme)
    names = [f"--z-{z}-bg" for z in ZONES]
    bad = [(a, b, round(deltaE(colour(t, a), colour(t, b)), 1)) for a, b in itertools.combinations(names, 2)
           if deltaE(colour(t, a), colour(t, b)) < 6]
    assert not bad, f"{theme}: zone backgrounds too alike: {bad}"


# ---------- readability ----------
@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("zone", ZONES)
def test_text_on_every_zone_background_has_4_5_contrast(theme, zone):
    t = tokens(theme)
    r = ratio(colour(t, "--text"), colour(t, f"--z-{zone}-bg"))
    assert r >= 4.5, f"{theme}: --text on --z-{zone}-bg = {r:.2f}"


def labelButtonTextToken(label):
    for s, b in cssRules():
        if s in (f".label-btn[data-label={label}]", f'.label-btn[data-label="{label}"]'):
            m = re.search(r"(?<![\w-])color:\s*var\((--[\w-]+)\)", b)
            if m:
                return m.group(1)
    return None


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("label", list(LABEL_BG))
def test_resting_label_button_text_has_4_5_contrast_on_its_tint(theme, label):
    tok = labelButtonTextToken(label)
    assert tok, f"no resting colour rule for .label-btn[data-label={label}]"
    t = tokens(theme)
    r = ratio(colour(t, tok), colour(t, LABEL_BG[label]))
    assert r >= 4.5, f"{theme}: {label} text {tok} on {LABEL_BG[label]} = {r:.2f}"


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("name", ["--z-source", "--z-user", "--z-bot", "--z-reply"])
def test_zone_accent_has_3_contrast_on_surface(theme, name):
    t = tokens(theme)
    r = ratio(colour(t, name), colour(t, "--surface"))
    assert r >= 3.0, f"{theme}: {name} on --surface = {r:.2f}"


def test_zone_accent_headings_are_readable_on_their_zone_background():
    """Any heading/tag rule colouring text with --z-<zone> needs 4.5:1 on --z-<zone>-bg, in both themes."""
    found = []
    for s, b in cssRules():
        if not re.search(r"\bh[1-6]\b|heading|title|\.tag\b|\.lbl\b|summary", s):
            continue
        m = re.search(r"(?<![\w-])color:\s*var\(--z-(source|user|bot|reply)\)", b)
        if m:
            found.append((s, m.group(1)))
    assert found, "no heading rule uses a zone accent colour (e.g. the Source heading)"
    for theme in THEMES:
        t = tokens(theme)
        for s, zone in found:
            r = ratio(colour(t, f"--z-{zone}"), colour(t, f"--z-{zone}-bg"))
            assert r >= 4.5, f"{theme}: heading {s!r} --z-{zone} on --z-{zone}-bg = {r:.2f}"


# ---------- selectors use the zone tokens ----------
@pytest.mark.parametrize("pattern,prefix,what", [
    (SOURCE, r"--z-source-bg", ".source background"),
    (SOURCE, r"--z-source\)", ".source accent"),
    (r"\.reply-box\b", r"--z-reply-bg", ".reply-box background"),
    (r"\.reply-box\b", r"--z-reply\)", ".reply-box border"),
    (USER_BUBBLE, r"--z-user-bg", "user bubble"),
    (BOT_BUBBLE, r"--z-bot-bg", "bot bubble"),
    (r"\.label-btn\b", r"--c-(faithful|halluc|uncertain)-bg", ".label-btn tint"),
])
def test_selector_references_its_zone_token(pattern, prefix, what):
    assert rulesFor(pattern, prefix), f"no CSS rule for {what} uses var({prefix}...)"


# ---------- guide sections ----------
def guideSection():
    m = re.search(r'<section id="guide"[^>]*>(.*?)</section>', staticText("guideline.html"), re.S)
    assert m, 'guideline.html has no <section id="guide">'
    return m.group(1)


@pytest.mark.parametrize("cls", SECTIONS)
def test_guide_has_each_g_sec_section_exactly_once(cls):
    tags = re.findall(r"<(?:div|section|article|details)\b([^>]*)>", guideSection())
    hits = [a for a in tags if re.search(r'class="[^"]*\bg-sec\b[^"]*"', a)
            and re.search(rf'class="[^"]*\b{cls}\b[^"]*"', a)]
    assert len(hits) == 1, f"{cls}: found {len(hits)} sections with classes g-sec + {cls}"
