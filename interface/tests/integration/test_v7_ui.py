"""Contract v7: condensed guide, light/dark theme toggle, no quick tags. Parses static files; serves them over HTTP."""
import html as htmllib
import os
import re
from pathlib import Path

import pytest

from conftest import IF, makeRows, request, startServer, stopServer, writeSheet

pytestmark = pytest.mark.integration

MD = Path(os.environ.get(
    "DEVLABEL_GUIDE_MD",
    IF.parents[2] / "misc docs" / "Platform_Instructions_Hallucination.md"))
DRIVE = "https://drive.google.com/file/d/1hQ-PhWt5R2YBbBmjlh5sdpDfMxYGt1ob/view?usp=sharing"
LINK_TEXT = "Open the full guide (PDF)"
THEMES = ["dark", "light"]


def staticText(name):
    return (IF / "static" / name).read_text(encoding="utf-8")


# ---------- 1. quick tags and tiebreaker hint are gone ----------
@pytest.mark.parametrize("name", ["index.html", "app.js", "style.css"])
@pytest.mark.parametrize("needle", ["comment-tags", "tag-chip", "tags-label", "decision-hint", "hint-pill"])
def test_removed_quick_tag_and_hint_names_do_not_appear(name, needle):
    assert needle not in staticText(name)


def test_comment_textarea_still_exists():
    assert 'id="comment"' in staticText("index.html")


# ---------- 2. condensed guide ----------
def guideHtml():
    m = re.search(r'<section id="guide"[^>]*>(.*?)</section>', staticText("guideline.html"), re.S)
    assert m, 'guideline.html has no <section id="guide">'
    return m.group(1)


def plainText(fragment):
    """Inline tags vanish, block tags become a space, entities decoded, whitespace collapsed."""
    t = re.sub(r"</?(strong|em|code|span|a|b|i)\b[^>]*>", "", fragment)
    t = re.sub(r"<[^>]+>", " ", t)
    return re.sub(r"\s+", " ", htmllib.unescape(t)).strip()


def cleanMd(s):
    s = s.replace("**", "").replace("`", "").replace("[link to full guide]", LINK_TEXT)
    return re.sub(r"\s+", " ", s).strip()


def mdPieces():
    """Every heading, paragraph, list item and table cell of the md, in order, markup stripped."""
    assert MD.exists(), f"guide md not found: {MD}"
    pieces, para = [], []

    def flush():
        if para:
            pieces.append(cleanMd(" ".join(para)))
            para.clear()

    for line in MD.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if not s:
            flush()
        elif s.startswith("#"):
            flush()
            pieces.append(cleanMd(s.lstrip("#")))
        elif re.fullmatch(r"\|[\s|:-]+\|", s):
            continue
        elif s.startswith("|"):
            flush()
            pieces.extend(cleanMd(c) for c in s.strip("|").split("|"))
        elif re.match(r"(- |\d+\.\s)", s):
            flush()
            pieces.append(cleanMd(re.sub(r"^(- |\d+\.\s)", "", s)))
        else:
            para.append(s)
    flush()
    return pieces


def test_guideline_html_has_exactly_one_guide_section():
    t = staticText("guideline.html")
    assert len(re.findall(r'<section\b[^>]*\bid="guide"', t)) == 1
    assert t.count("<section") == 1


def test_no_guide_left_or_guide_right_anywhere_in_static():
    for f in (IF / "static").iterdir():
        if f.is_file():
            t = f.read_text(encoding="utf-8", errors="ignore")
            assert "guide-left" not in t and "guide-right" not in t, f.name


@pytest.mark.skipif(not MD.exists(), reason="guide md not found")
def test_guide_text_contains_every_md_piece_in_order_and_nothing_else():
    text, pos, gaps = plainText(guideHtml()), 0, []
    for piece in mdPieces():
        i = text.find(piece, pos)
        assert i >= 0, f"md text missing or out of order: {piece!r}"
        gaps.append(text[pos:i].strip())
        pos = i + len(piece)
    gaps.append(text[pos:].strip())
    extra = [g for g in gaps if g and g != LINK_TEXT]
    assert extra == [], f"text in the guide that is not in the md: {extra}"
    assert text.count(LINK_TEXT) == 2  # one under the H1, one from the md's last line


@pytest.mark.skipif(not MD.exists(), reason="guide md not found")
def test_red_flag_table_has_six_body_rows_with_the_md_first_cells():
    tbl = re.search(r"<table\b.*?</table>", guideHtml(), re.S).group(0)
    body = [r for r in re.findall(r"<tr\b.*?</tr>", tbl, re.S) if "<td" in r]
    heads = [plainText(h) for h in re.findall(r"<th\b.*?</th>", tbl, re.S)]
    assert heads == ["Red flag", "Snippet", "Reply"]
    assert len(body) == 6
    firsts = [plainText(re.findall(r"<td\b.*?</td>", r, re.S)[0]) for r in body]
    md_rows = [l for l in MD.read_text(encoding="utf-8").splitlines() if l.startswith("|")][2:]
    expected = [cleanMd(l.strip().strip("|").split("|")[0]) for l in md_rows]
    assert len(expected) == 6 and firsts == expected


def test_every_full_guide_link_has_the_exact_href_target_and_rel_and_there_are_at_least_two():
    full = [a for a in re.findall(r"<a\b[^>]*>", guideHtml()) if "full-guide-link" in a]
    assert len(full) >= 2
    for a in full:
        assert f'href="{DRIVE}"' in a, a
        assert 'target="_blank"' in a and 'rel="noopener noreferrer"' in a, a


def test_the_guide_has_no_links_other_than_the_full_guide_link():
    links = re.findall(r"<a\b[^>]*>", guideHtml())
    assert links and all('class="full-guide-link"' in a for a in links)


@pytest.mark.parametrize("cls", ["faithful", "hallucination", "uncertain"])
def test_label_word_spans_exist_in_the_labels_list(cls):
    assert re.search(rf'<span class="{cls}">{cls} \(\d\)</span>', guideHtml())


def test_index_guideline_panel_holds_aside_guide_containing_guide_back():
    t = staticText("index.html")
    panel = t[t.index('id="guideline-panel"'):]
    aside = re.search(r'<aside\b[^>]*\bid="guide"[^>]*>(.*?)</aside>', panel, re.S)
    assert aside and 'id="guide-back"' in aside.group(1)
    assert t.count('id="guide"') == 1 and t.count('id="guide-back"') == 1


# ---------- 3. theme toggle ----------
@pytest.mark.parametrize("name", ["index.html", "admin.html"])
def test_inline_head_script_reads_theme_from_localStorage_before_the_stylesheet(name):
    t = staticText(name)
    head = t[:t.index("</head>")]
    scripts = [m for m in re.finditer(r"<script>(.*?)</script>", head, re.S) if "devset_theme" in m.group(1)]
    assert scripts, "no inline theme script in <head>"
    body = scripts[0].group(1)
    assert "localStorage.getItem" in body and "try" in body and "catch" in body
    assert "dataset.theme" in body
    assert scripts[0].start() < head.index('<link rel="stylesheet"')


@pytest.mark.parametrize("name", ["index.html", "admin.html"])
def test_theme_toggle_button_exists_exactly_once_and_is_a_button(name):
    t = staticText(name)
    assert t.count('id="theme-toggle"') == 1
    tag = re.search(r'<button\b[^>]*id="theme-toggle"[^>]*>', t).group(0)
    assert 'type="button"' in tag


def stripCss(name="style.css"):
    return re.sub(r"/\*.*?\*/", "", staticText(name), flags=re.S)


def test_light_theme_block_sets_color_scheme_light():
    m = re.search(r':root\[data-theme="light"\]\s*\{([^{}]*)\}', stripCss())
    assert m, 'style.css has no :root[data-theme="light"] block'
    assert re.search(r"color-scheme:\s*light", m.group(1))


def test_admin_page_takes_both_themes_from_style_css_and_hard_codes_no_colours():
    t = staticText("admin.html")
    assert t.index('href="/style.css"') < t.index('href="/admin.css"')
    assert not re.findall(r"#[0-9a-fA-F]{3,8}\b", stripCss("admin.css")), "admin.css must use tokens only"


def tokens(theme):
    css = stripCss()
    dark = dict(re.findall(r"(--[\w-]+)\s*:\s*([^;]+);", re.search(r":root\s*\{([^{}]*)\}", css).group(1)))
    if theme == "dark":
        return dark
    m = re.search(r':root\[data-theme="light"\]\s*\{([^{}]*)\}', css)
    assert m, "no light token block"
    return {**dark, **dict(re.findall(r"(--[\w-]+)\s*:\s*([^;]+);", m.group(1)))}


def lum(h):
    h = h.strip().lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    ch = [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in ch]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def ratio(a, b):
    hi, lo = sorted((lum(a), lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("fg", ["--text", "--text-muted"])
@pytest.mark.parametrize("bg", ["--bg", "--surface", "--surface-2"])
def test_text_tokens_have_4_5_contrast_on_every_background(theme, fg, bg):
    t = tokens(theme)
    assert ratio(t[fg], t[bg]) >= 4.5, f"{theme}: {fg} on {bg} = {ratio(t[fg], t[bg]):.2f}"


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("fg", ["--c-faithful", "--c-halluc", "--c-uncertain", "--unlabelled"])
def test_label_colour_tokens_have_3_contrast_on_surface(theme, fg):
    t = tokens(theme)
    assert ratio(t[fg], t["--surface"]) >= 3.0, f"{theme}: {fg} = {ratio(t[fg], t['--surface']):.2f}"


def labelTextColourTokens():
    """var(--x) used as the colour of label-coloured TEXT: guide spans and the resting label buttons."""
    out = {}
    for sel, body in re.findall(r"([^{}]+)\{([^{}]*)\}", stripCss()):
        s = sel.strip()
        for cls in ("faithful", "hallucination", "uncertain"):
            if s in (f".guide .{cls}", f".label-btn[data-label={cls}]", f'.label-btn[data-label="{cls}"]'):
                m = re.search(r"(?<![\w-])color:\s*var\((--[\w-]+)\)", body)
                if m:
                    out[s] = m.group(1)
    return out


def test_label_coloured_text_rules_exist_for_guide_spans_and_buttons():
    assert len(labelTextColourTokens()) >= 6  # 3 spans + 3 buttons


@pytest.mark.parametrize("theme", THEMES)
def test_label_coloured_text_has_4_5_contrast_on_surface(theme):
    t = tokens(theme)
    for sel, tok in labelTextColourTokens().items():
        assert ratio(t[tok], t["--surface"]) >= 4.5, f"{theme}: {sel} uses {tok} = {ratio(t[tok], t['--surface']):.2f}"


def test_style_css_has_no_backdrop_filter_at_all():
    assert "backdrop-filter" not in stripCss()


def test_no_hard_coded_bot_eye_colour_left_in_index_html():
    assert "#0b1530" not in staticText("index.html").lower()


# ---------- served over HTTP ----------
@pytest.fixture(scope="module")
def plainServer(tmp_path_factory):
    d = tmp_path_factory.mktemp("v7data")
    writeSheet(d / "dev_en.csv", makeRows(3))
    srv = startServer(d)
    yield srv
    stopServer(srv)


@pytest.mark.parametrize("path", ["/guideline.html", "/style.css", "/admin"])
def test_static_page_is_served_with_200(plainServer, path):
    status, _, body = request(plainServer, "GET", path)
    assert status == 200 and body


def test_served_guideline_is_the_one_section_guide(plainServer):
    _, _, body = request(plainServer, "GET", "/guideline.html")
    assert body.decode("utf-8").count('<section id="guide"') == 1


@pytest.mark.parametrize("page", ["index.html", "admin.html"])
def test_every_local_script_and_stylesheet_a_page_references_is_served(plainServer, page):
    refs = re.findall(r'<(?:script[^>]*\ssrc|link[^>]*\shref)="(/[^"]+)"', staticText(page))
    assert refs
    for ref in refs:
        assert request(plainServer, "GET", ref)[0] == 200, f"{page} references {ref} but the server 404s it"


def test_the_admin_link_in_index_html_points_at_a_served_page(plainServer):
    href = re.search(r'<a href="(/admin[^"]*)"', staticText("index.html")).group(1)
    assert request(plainServer, "GET", href)[0] == 200, href


def test_language_names_wrap_instead_of_being_cut_off_with_an_ellipsis():
    rule = re.search(r"\.lang-name\s*\{([^{}]*)\}", stripCss()).group(1)
    assert "ellipsis" not in rule and "nowrap" not in rule, rule
