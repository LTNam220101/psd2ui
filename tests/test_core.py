"""Regression tests for the pure logic of psd2ui (no Photoshop, no browser, no PSD files)."""

import json
import re

import pytest

from psd2ui import bench, compare, mapping, plan, popup, react
from psd2ui import psd as P


# ------------------------------------------------------------------ react: HTML/CSS -> TSX/SCSS

def test_simple_px_values_use_px2res_mixin():
    _, scss = react.convert('<div class="stage"></div>',
                            ".a { padding: 10px 20px; margin: 0 auto; border-radius: 44.5px; letter-spacing: -0.2px; }", "X")
    assert '@include px2res(padding, 10, 20);' in scss
    assert 'margin: 0 auto;' in scss  # no px: copied unchanged
    assert '@include px2res(border-radius, 44.5);' in scss
    assert '@include px2res(letter-spacing, -0.2);' in scss


def test_complex_px_values_are_expanded_for_both_aspect_ratios():
    _, scss = react.convert('<div class="stage"></div>', ".a { text-shadow: 4px 8px 0 #000, -2px 0 1px #fff; }", "X",
                            stage_w=1920, stage_h=1080)
    assert "text-shadow: 0.3704vh 0.7407vh 0 #000, -0.1852vh 0 0.0926vh #fff;" in scss
    assert "@include widescreen {" in scss and "0.2083vw 0.4167vw" in scss


def test_keyframes_get_vh_only_because_media_cannot_nest():
    _, scss = react.convert('<div class="stage"></div>',
                            "@keyframes up { from { transform: translateY(-10px); } }", "X")
    assert "translateY(-0.9259vh)" in scss
    assert "widescreen" not in scss


def test_stage_is_forced_to_design_size_and_assets_rewritten():
    _, scss = react.convert('<div class="stage"></div>',
                            ".stage { width: 5px; overflow: hidden; background: url('assets/bg.jpg'); }", "X")
    assert scss.count("px2res(width") == 1 and "px2res(width, 1920)" in scss
    assert "url(/images/bg.jpg)" in scss


def test_tsx_conventions():
    tsx, _ = react.convert(
        '<div class="stage"><button class="a b">Lượt {1}</button>'
        '<span class="t" data-field="user.turns" data-psd="3">2</span><img src="assets/x.png" alt=""></div>',
        ".a{}", "Home")
    assert "import clsx from 'clsx'" in tsx
    assert "className={clsx(style['a'], style['b'])}" in tsx
    assert "type=\"button\"" in tsx
    assert "Lượt {'{'}1{'}'}" in tsx          # JSX-special characters escaped, Vietnamese kept
    assert "{/* TODO: replace with API: user.turns */}" in tsx
    assert "data-psd" not in tsx and "data-field" not in tsx
    assert 'src="/images/x.png"' in tsx and "/>" in tsx


def test_component_name_must_be_identifier():
    with pytest.raises(ValueError):
        react.convert("<div></div>", "", "bad name")


# ------------------------------------------------------------------ psd helpers

@pytest.mark.parametrize("ps,weight,italic", [
    ("CruyffSansVN-Medium", 500, False), ("BalooBhaina2-ExtraBold", 800, False), ("X-Bold", 700, False),
    ("X-BoldItalic", 700, True), ("Plain", 400, False), ("X-Heavy", 800, False), ("X-Black", 900, False),
])
def test_font_guess(ps, weight, italic):
    g = P.font_guess(ps)
    assert (g["weight"], g["italic"]) == (weight, italic)


def test_slugify_handles_vietnamese():
    assert P.slugify("CỘT MỐC") == "cot_moc"
    assert P.slugify("Đăng nhập!") == "dang_nhap"


@pytest.mark.parametrize("name,expected", [
    ("Layer 15 copy", None), ("huaban-7094816076", None), ("Shape 647", None), ("Group 8", None),
    ("vector smart object copy 3", None), ("1544b218cb7f8fef", None),
    ("CỘT MỐC", "cot_moc"), ("Menu copy", "menu"), ("button play", "button_play"),
])
def test_clean_name_rejects_generic_photoshop_names(name, expected):
    assert plan.clean_name(name) == expected


# ------------------------------------------------------------------ popup conventions

def test_popup_info_slug_and_roles():
    mp = {"units": {"a": {"role": "modal", "component": "ModalClaimMilestone"},
                    "b": {"role": "alert", "component": "PopupWin", "alert_type": "confirm"},
                    "c": {"role": "screen", "component": "Home"}}}
    assert popup.info("a", mp) == ("modal", "claim-milestone", "success")
    assert popup.info("b", mp) == ("alert", "win", "confirm")
    assert popup.info("c", mp) is None


def test_install_block_is_idempotent_and_removable(tmp_path):
    f = tmp_path / "_modal.scss"
    f.write_text(".keep { color: red; }\n")
    one = "// psd2ui:u begin\n.a{}\n// psd2ui:u end\n"
    assert popup.install_block(f, one, "u") == "added"
    assert popup.install_block(f, one.replace(".a{}", ".b{}"), "u") == "updated"
    text = f.read_text()
    assert text.count("psd2ui:u begin") == 1 and ".b{}" in text and ".a{}" not in text and ".keep" in text
    assert popup.remove_block(f, "u") and not popup.remove_block(f, "u")
    assert "psd2ui:u" not in f.read_text() and ".keep" in f.read_text()


# ------------------------------------------------------------------ mapping validation

def _unit(tmp_path, name="u1"):
    d = tmp_path / name
    d.mkdir()
    (d / "manifest.json").write_text(json.dumps({
        "unit": name, "kind": "screen", "screen": name, "size": [10, 10],
        "tree": [{"type": "text", "id": "t1"}, {"type": "image", "id": "img"}]}))


def test_mapping_validation(tmp_path):
    _unit(tmp_path)
    ok = {"units": {"u1": {"component": "Home", "role": "screen"}}, "elements": {"u1": {"t1": {"field": "a.b"}}},
          "animations": {"u1": {"img": {"preset": "float", "trigger": "idle"}}}, "split": [{"id": 3, "name": "x"}]}
    assert mapping.validate(tmp_path, ok) == []
    bad = {"units": {"u1": {"component": "Rules", "role": "modal", "size": "huge"}, "nope": {}},
           "elements": {"u1": {"zzz": {}}},
           "animations": {"u1": {"img": {"preset": "wobble"}, "t1": {"preset": "float", "trigger": "hover"}}},
           "split": ["x"], "popups": "build"}
    probs = " | ".join(mapping.validate(tmp_path, bad))
    for expected in ("unknown unit 'nope'", "unknown element id 'zzz'", "unknown preset 'wobble'",
                     "is a idle preset, trigger says hover", "start with Modal", "split entry",
                     "size 'huge' (large|normal)", "\"build\" was replaced by \"frame\""):
        assert expected in probs
    alert = {"units": {"u1": {"component": "AlertOk", "role": "alert", "size": "large"}}}
    assert "alerts have one frame" in " ".join(mapping.validate(tmp_path, alert))
    assert mapping.validate(tmp_path, {"units": {"u1": {"component": "ModalA", "role": "modal", "size": "large"}},
                                       "popups": "manual"}) == []


# ------------------------------------------------------------------ verification logic

def test_text_check_flags_offset_size_and_missing_text():
    t = {"psd": 7, "content": "Lượt chơi: 2", "box": [100, 100, 200, 40], "size": 40.0, "color": "#ffffff",
         "family": "CruyffSansVN", "align": "left"}
    dom_ok = {"text": "Lượt chơi: 2", "psd": "7", "x": 100, "y": 100, "w": 200, "h": 40, "depth": 3, "fontSize": 40.0,
              "fontFamily": '"CruyffSansVN"', "fontWeight": "500", "color": "rgb(255, 255, 255)", "fill": "rgb(255, 255, 255)"}
    assert compare.text_check([t], [dom_ok], 4)[0]["issues"] == []
    off = dict(dom_ok, x=130, y=100, fontSize=30.0, fill="rgb(0, 0, 0)", color="rgb(0, 0, 0)")
    issues = " ".join(compare.text_check([t], [off], 4)[0]["issues"])
    assert "font-size" in issues and "offset" in issues and "color" in issues
    assert compare.text_check([t], [], 4)[0]["issues"] == ["NOT FOUND in page"]


# ------------------------------------------------------------------ bench regression gate

def _row(**kw):
    base = {"psd": "a.psd", "renderer": "photoshop", "errors": 0, "recon_mean": 1.0, "units": 1, "images": 5,
            "texts": 3, "t_total": 10.0}
    return {**base, **kw}


def test_bench_compare_gates_on_accuracy_and_errors_not_noise():
    base = [_row()]
    assert bench.compare([_row(recon_mean=1.3)], base)[0] == []            # within tolerance
    assert bench.compare([_row(recon_mean=2.0)], base)[0]                  # accuracy regression
    assert bench.compare([_row(errors=1)], base)[0]                        # new render error
    assert bench.compare([_row(failed="boom")], base)[0]                   # now crashes
    bad, notes = bench.compare([_row(images=9, t_total=30.0)], base)
    assert bad == [] and any("images" in n for n in notes) and any("slower" in n for n in notes)


# ------------------------------------------------------------------ render cache

def test_cache_renders_only_new_jobs_and_invalidates_on_psd_change(tmp_path):
    import os
    from PIL import Image
    from psd2ui.cache import RenderCache, cached_render
    psd = tmp_path / "a.psd"
    psd.write_bytes(b"x")
    calls = []

    def fake_render(js):
        calls.append(len(js))
        for k, _ in enumerate(js):
            yield k, Image.new("RGBA", (2, 2), (k, 0, 0, 255))

    jobs = [{"hide": [1], "show": []}, {"hide": [2], "show": []}]
    rc = RenderCache(tmp_path, psd, "photoshop")
    assert len(list(cached_render(fake_render, rc, jobs))) == 2 and calls == [2]
    jobs.append({"hide": [3], "show": [], "crop": [0, 0, 5, 5]})
    got = dict(cached_render(fake_render, RenderCache(tmp_path, psd, "photoshop"), jobs))
    assert calls == [2, 1] and set(got) == {0, 1, 2}               # only the new job rendered
    os.utime(psd, ns=(1, 1))                                        # PSD changed -> everything stale
    list(cached_render(fake_render, RenderCache(tmp_path, psd, "photoshop"), jobs))
    assert calls == [2, 1, 3]


# ------------------------------------------------------------------ draft layout

def _img(i, x, y, w=100, h=50):
    return {"type": "image", "id": f"i{i}", "file": f"assets/i{i}.png", "box": [x, y, w, h], "z": i}


def test_draft_lays_siblings_out_in_flow_and_keeps_exact_boxes():
    from psd2ui import draft
    row = {"type": "group", "id": "g1", "name": "Tabs", "box": [10, 20, 340, 50],
           "children": [_img(1, 130, 20), _img(2, 10, 20), _img(3, 250, 20)]}   # out of order, 20 px gaps
    lone = _img(4, 600, 500, 80, 80)
    manifest = {"size": [1920, 1080], "tree": [row, lone]}
    html, css, _ = draft.build(manifest, {}, {}, "u")
    assert "display: flex; flex-direction: row; gap: 20px;" in css
    assert html.index('class="i2"') < html.index('class="i1"') < html.index('class="i3"')  # DOM in visual order
    assert "position: absolute" not in css                                 # nothing overlaps: all in flow
    # the stage is a column: the row at padding 20/10, the lone image 430 px under it and 590 px to the right
    stage = css.split(".stage {")[1].split("}")[0]
    assert "padding: 20px 1240px 500px 10px;" in stage and "gap: 430px;" in stage
    assert ".i4 { margin-left: 590px; width: 80px; height: 80px;" in css


def test_xy_cut_stacks_rows_and_rows_of_rows():
    from psd2ui import draft
    boxes = [[0, 0, 300, 40],                                     # 0 title
             [0, 60, 90, 90], [100, 60, 90, 90], [200, 60, 90, 90],  # 1-3 a row of cards
             [0, 170, 140, 20], [0, 200, 140, 20],                # 4-5 a column on the left
             [160, 170, 140, 50]]                                 # 6 next to it
    assert draft.xy_cut(boxes) == ("column", [0, ("row", [1, 2, 3]), ("row", [("column", [4, 5]), 6])])
    # neighbours whose glows overlap by a few px still follow each other
    assert draft.xy_cut([[0, 0, 100, 50], [96, 0, 100, 50]]) == ("row", [0, 1])
    # a pinwheel separates along neither axis
    pin = [[0, 0, 60, 20], [60, 0, 20, 60], [20, 60, 60, 20], [0, 20, 20, 60]]
    assert draft.xy_cut(pin)[0] == "abs"


def test_partition_sends_the_overlapping_lower_rank_element_to_overlay():
    from psd2ui import draft
    card = {"box": [0, 0, 200, 300], "rank": 2, "z": 5}
    badge = {"box": [170, -10, 40, 40], "rank": 2, "z": 9}     # content over a card: the topmost goes
    title = {"box": [0, 320, 200, 30], "rank": 3, "z": 1}
    assert draft.partition([card, badge, title]) == ([0, 2], [1])
    art = {"box": [0, 0, 300, 80], "rank": 0, "z": 1}           # button art under its label: the art goes
    label = {"box": [50, 20, 200, 40], "rank": 3, "z": 2}
    glow = {"box": [295, 0, 100, 80], "rank": 0, "z": 3}        # 5 px of glow overlap: still in flow
    assert draft.partition([art, label, glow]) == ([1, 2], [0])
    assert draft.partition([{**title, "force": True}]) == ([], [0])  # the header is always an overlay


def test_stack_turns_offsets_into_padding_gap_margins_and_alignment():
    from psd2ui import draft
    box = [0, 0, 400, 300]
    c, k = draft.stack("column", box, [[100, 20, 200, 50], [100, 90, 200, 50], [100, 160, 200, 50]])
    assert c["padding"] == "20px 100px 90px 100px" and c["gap"] == "20px" and c["align-items"] == "flex-start"
    assert k == [{}, {}, {}]
    c, k = draft.stack("column", box, [[0, 0, 400, 40], [150, 60, 100, 40], [20, 130, 50, 40]])
    assert "gap" not in c and k[1] == {"margin-top": "20px", "align-self": "center"}  # centred one: align-self
    assert k[2] == {"margin-top": "30px", "margin-left": "20px"}
    c, _ = draft.stack("row", [0, 0, 300, 100], [[0, 10, 100, 80], [150, 30, 100, 40]], pad=False)
    assert c["align-items"] == "center" and "padding" not in c and c["gap"] == "50px"
    c, k = draft.stack("row", [0, 0, 300, 100], [[0, 0, 100, 100], [96, 0, 100, 100]], pad=False)
    assert "gap" not in c and k[1]["margin-left"] == "-4px"          # overlapping glows: a negative margin
    _, k = draft.stack("column", [0, 0, 100, 100], [[0, 0, 100, 80], [0, 90, 100, 80]])  # scroll content
    assert all(d["flex-shrink"] == "0" for d in k)


def test_draft_puts_overlays_absolute_in_their_group_and_keeps_paint_order():
    from psd2ui import draft
    card = {"type": "group", "id": "g1", "name": "card", "box": [100, 100, 220, 320], "children": [
        _img(1, 100, 100, 200, 300), _img(2, 280, 100, 40, 40),
        {"type": "text", "id": "t1", "psd": 1, "z": 3, "box": [120, 410, 100, 20], "content": "Name",
         "font_postscript": "X", "css": {"font-size": "20px", "line-height": "20px", "color": "#fff"}}]}
    card["children"][0]["name"] = "reward"   # the card picture: content
    card["children"][1]["name"] = "badge"
    html, css, _ = draft.build({"size": [1920, 1080], "tree": [card]}, {}, {}, "u")
    assert ".i2 { position: absolute; left: 180px; top: 0px;" in css    # the badge, relative to the card
    assert css.count("position: absolute") == 1
    assert "gap: 10px;" in css.split(".card {")[1].split("}")[0]        # the card picture, then its name
    assert "position: relative" in css.split(".card {")[1].split("}")[0]  # containing block of its overlay
    assert html.index('class="i1"') < html.index('class="i2"')          # badge painted after the card


def test_draft_applies_mapping_fields_lists_and_motion():
    from psd2ui import draft
    items = [_img(i, 10 + 120 * i, 0) for i in range(3)]
    manifest = {"size": [1920, 1080], "tree": [{"type": "group", "id": "g9", "name": "Rewards",
                                                  "box": [10, 0, 340, 50], "children": items}]}
    mp = {"lists": {"u": [{"field": "rewards", "elements": ["i0", "i1", "i2"]}]},
          "animations": {"u": {"g9": {"preset": "float", "trigger": "idle", "delay": 0.3}}}}
    html, css, _ = draft.build(manifest, {}, mp, "u")
    assert 'class="rewards" data-list="rewards"' in html and 'data-anim="float"' in html
    assert "@keyframes float" in css and "animation-delay: 0.3s" in css


def test_draft_images_are_img_for_content_and_backgrounds_for_decor():
    from psd2ui import draft
    tree = [_img(1, 0, 0, 1920, 1080), _img(2, 100, 100, 80, 80), _img(3, 300, 100, 300, 80),
            {"type": "text", "id": "t1", "psd": 1, "z": 9, "box": [350, 120, 200, 40], "content": "Play",
             "font_postscript": "X", "css": {"font-size": "40px", "line-height": "40px", "color": "#fff"}},
            _img(4, 700, 100, 80, 80), _img(5, 900, 100, 80, 80), _img(6, 1000, 100, 1500, 900)]
    for n, name in zip(tree, ["art", "reward icon", "btn", None, "frame", "decor star", "gift"]):
        if name:
            n["name"] = name
    tree[5]["psd"] = [77]
    mp = {"split": [{"id": 77, "name": "star"}], "images": {"u": {"i4": "content"}}}
    html, css, notes = draft.build({"size": [1920, 1080], "tree": tree}, {}, mp, "u")
    imgs = set(re.findall(r'<img class="(i\d)" src="assets/i\d.png" alt="([^"]*)"', html))
    assert imgs == {("i2", "reward icon"), ("i4", "frame"), ("i5", "decor star")}  # item name, override, split
    assert ".i2 {" in css and "object-fit: contain" in css.split(".i2 {")[1].split("}")[0]
    for decor in ("i1", "i3", "i6"):                       # large art, button art under its label, large "gift"
        assert f"url('assets/{decor}.png')" in css and f'<img class="{decor}"' not in html
    assert any("3 <img>" in n and "3 CSS background" in n for n in notes)
    assert any("i6 decor: item-like name but large" in n for n in notes)


def test_draft_scroll_container_keeps_the_visible_box_and_drops_scrollbar_art():
    from psd2ui import draft
    rows = [_img(i, 100, 100 + 60 * i, 400, 50) for i in range(6)]           # 6 rows, the mask shows 3.5
    table = {"type": "group", "id": "g5", "name": "table", "box": [100, 100, 400, 200], "children": rows}
    bar = _img(9, 520, 100, 8, 200)
    bar["name"] = "scroll"
    mp = {"scroll": {"u": [{"id": "g5", "axis": "y"}]}}
    html, css, notes = draft.build({"size": [1920, 1080], "tree": [table, bar]}, {}, mp, "u")
    rule = css.split(".table {")[1].split("}")[0]
    assert "height: 200px;" in rule and "overflow-y: auto;" in rule and "overflow-x: hidden;" in rule
    assert css.count("flex-shrink: 0") == 6                    # the rows beyond the box keep their size
    assert "i9" not in html and any("scrollbar art left out" in n and "i9" in n for n in notes)
    # a list item id: the list's own wrapper scrolls, the header above it stays
    head = _img(8, 100, 40, 400, 50)
    body = {"type": "group", "id": "g6", "name": "history", "box": [100, 40, 400, 410], "children": [head, *rows]}
    mp = {"lists": {"u": [{"field": "rows", "elements": [r["id"] for r in rows]}]},
          "scroll": {"u": [{"id": "i5", "axis": "y"}]}}
    html, css, _ = draft.build({"size": [1920, 1080], "tree": [body]}, {}, mp, "u")
    wrapper = re.search(r'<div class="([\w-]+)" data-list="rows">', html).group(1)
    assert "overflow-y: auto" in css.split(f".{wrapper} {{")[1].split("}")[0]
    assert "overflow" not in css.split(".history {")[1].split("}")[0]
    # in a large modal (haveScroll) the content area scrolls: no second scroll box
    d = draft.Draft({"size": [1920, 1080], "tree": [table]}, {}, {"scroll": {"u": [{"id": "g5"}]}}, "u",
                    scroll_host=True)
    d.emit_children([table], [0, 0, 1920, 1080], 1, "body", backdrop=False)
    assert not any("overflow" in r for r in d.css) and any("no second scroll box" in n for n in d.summary())


def test_text_without_font_file_is_centred_on_its_ink_box():
    from psd2ui import draft
    n = {"type": "text", "content": "Hi", "box": [100, 200, 40, 20], "font_postscript": "Nope-Bold",
         "css": {"font-size": "20px", "line-height": "30px", "text-align": "left"}}
    box, _ = draft.line_box(n, {})
    assert box[1] == 200 + 10 - 15 and box[3] == 30


# ------------------------------------------------------------------ shared header / background

def test_split_header_moves_header_to_stage_coordinates_with_its_rules():
    from psd2ui import react
    html = ('<div class="stage"><div class="frame"><div class="menu" data-header><div class="menu__tab"></div></div>'
            '<div class="table"></div></div></div>')
    css = (".stage { position: relative; } .frame { position: absolute; left: 29px; top: 18px; }"
           " .menu { position: absolute; left: 14px; top: 0px; width: 100px; }"
           " .menu__tab { width: 10px; animation: pulse 1s infinite; } .table { width: 5px; }"
           " @keyframes pulse { 50% { opacity: .5; } }")
    page_html, page_css, head_html, head_css, note = react.split_header(html, css)
    assert "menu" not in page_html and 'class="table"' in page_html
    assert head_html.startswith('<header class="menu">') and "data-header" not in head_html
    assert ".menu__tab" in head_css and ".menu__tab" not in page_css and ".table" in page_css
    assert "@keyframes pulse" in head_css and "@keyframes pulse" in page_css
    assert "left: 43px;" in head_css and "top: 18px;" in head_css and "z-index: 500;" in head_css
    assert note is None
    assert react.split_header('<div class="stage"></div>', "") is None


def test_split_header_flags_an_ancestor_without_known_offset():
    from psd2ui import react
    html = '<div class="stage"><div class="row"><div class="menu" data-header></div></div></div>'
    css = ".row { display: flex; } .menu { position: absolute; left: 5px; top: 5px; }"
    assert "row" in react.split_header(html, css)[4]


def test_shared_background_page_stage_is_transparent():
    from psd2ui import react
    css = ".stage { position: relative; background: url('assets/bg.jpg') no-repeat; background-size: 100% 100%; }"
    _, scss = react.convert('<div class="stage"></div>', css, "Home", stage_background="transparent")
    stage = scss.split(".stage {", 1)[1].split("}", 1)[0]
    assert "background: transparent;" in stage and "url(" not in stage and "background-size" not in stage


# ------------------------------------------------------------------ verify matching

def _dom_text(text, x, y, w, h, depth=10):
    return {"text": text, "psd": None, "x": x, "y": y, "w": w, "h": h, "depth": depth, "fontSize": 20.0,
            "fontFamily": "Arial", "fontWeight": "400", "color": "rgb(0, 0, 0)", "fill": "rgb(0, 0, 0)"}


def test_repeated_texts_pair_with_the_copy_at_their_own_place_not_its_wrapper():
    from psd2ui import compare
    targets = [{"psd": i, "content": "500.000", "box": [100, 100 + 100 * i, 80, 20], "size": 20.0, "color": None,
                "family": "Arial", "align": "left"} for i in range(3)]
    dom = []
    for i in (2, 0, 1):  # page order differs from PSD order
        y = 100 + 100 * i
        dom.append(_dom_text("500.000", 60, y - 10, 160, 40, depth=9))   # bar wrapper centred on its label
        dom.append(_dom_text("500.000", 100, y, 80, 20))
    rows = compare.text_check(targets, dom, 4)
    assert [r["issues"] for r in rows] == [[], [], []]
    assert [r["dy"] for r in rows] == [0, 0, 0]


def test_image_check_reports_moved_and_missing_images():
    from psd2ui import compare
    regions = [{"id": "a", "name": "a", "box": [10, 10, 50, 50], "file": "icon.png"},
               {"id": "b", "name": "b", "box": [200, 10, 50, 50], "file": "icon.png"},
               {"id": "c", "name": "c", "box": [0, 0, 10, 10], "file": "gone.png"},
               {"id": "g", "name": "group", "box": [0, 0, 300, 100]}]
    dom = [{"file": "icon.png", "cls": "x", "x": 206, "y": 10, "w": 50, "h": 50},
           {"file": "icon.png", "cls": "x", "x": 10.5, "y": 10, "w": 50, "h": 50}]
    rows = {r["id"]: r["issues"] for r in compare.image_check(regions, dom)}
    assert rows["a"] == [] and rows["b"] == ["box off by x+6 y+0 w+0 h+0px"]
    assert rows["c"][0].startswith("NOT FOUND") and "g" not in rows


# ------------------------------------------------------------------ viewports

def test_parse_viewports():
    from psd2ui import compare
    assert compare.parse_viewports("default") == compare.DEFAULT_VIEWPORTS
    assert compare.parse_viewports("1366x768, 2560×1080") == [(1366, 768), (2560, 1080)]
    import pytest
    with pytest.raises(ValueError):
        compare.parse_viewports("1366-768")


def test_flat_bands_around_the_stage_mean_the_background_does_not_cover():
    import numpy as np
    from PIL import Image
    from psd2ui import compare
    a = np.full((100, 300, 3), 89, np.uint8)               # #595959 bands
    a[:, 50:250] = np.random.default_rng(0).integers(0, 255, (100, 200, 3))
    assert compare.bands_flat(Image.fromarray(a), [50, 0, 200, 100]) == "#595959"
    a[:, :50] = np.random.default_rng(1).integers(0, 255, (100, 50, 3))   # covered by an image
    a[:, 250:] = a[:, :50]
    assert compare.bands_flat(Image.fromarray(a), [50, 0, 200, 100]) is None
    assert compare.bands_flat(Image.fromarray(a), [0, 0, 300, 100]) is None  # no bands at 16:9


def test_scaled_dom_is_checked_in_stage_px():
    from psd2ui import compare
    t = {"psd": 1, "content": "Hi", "box": [100, 100, 40, 20], "size": 20.0, "color": None, "family": "Arial",
         "align": "left"}
    d = _dom_text("Hi", 100 * 0.5, 100 * 0.5, 20, 10)
    d["fontSize"] = 10.0
    assert compare.text_check([t], compare._scaled([d], 0.5), 4)[0]["issues"] == []


# ------------------------------------------------------------------ render: Photoshop bypass for plain layers

def _plain_psd():
    """40x30 RGB document with three 10x10 opaque red pixel layers side by side (ids 1-3)."""
    from PIL import Image
    from psd_tools import PSDImage
    from psd_tools.api.layers import PixelLayer
    from psd_tools.constants import Tag
    psd = PSDImage.new("RGB", (40, 30))
    for i in range(3):
        layer = PixelLayer.frompil(Image.new("RGBA", (10, 10), (255, 0, 0, 255)), psd, f"l{i}", top=5, left=2 + 12 * i)
        layer.tagged_blocks.set_data(Tag.LAYER_ID, i + 1)
    return psd, list(psd)


def test_only_plain_raster_jobs_bypass_photoshop():
    from psd_tools.constants import BlendMode, Tag
    from psd_tools.psd.descriptor import Bool, Descriptor
    from psd2ui import render
    job = {"hide": [], "show": [], "transparent": True, "crop": None}
    psd, (a, b, c) = _plain_psd()
    assert render.local_layers(psd, job) == [a, b, c]
    assert render.local_layers(psd, {**job, "transparent": False}) is None  # artboard colour shows through
    b.clipping = True
    assert render.local_layers(psd, job) is None
    assert render.local_layers(psd, {**job, "hide": [2]}) == [a, c]       # the job hides the clipped layer
    b.clipping = False
    c.blend_mode = BlendMode.SCREEN
    assert render.local_layers(psd, job) is None
    c.blend_mode = BlendMode.NORMAL
    fx, shadow = Descriptor(classID=b"null"), Descriptor(classID=b"DrSh")
    shadow[b"enab"], shadow[b"present"], fx[b"masterFXSwitch"], fx[b"DrSh"] = Bool(True), Bool(True), Bool(True), shadow
    a.tagged_blocks.set_data(Tag.OBJECT_BASED_EFFECTS_LAYER_INFO, fx)
    assert render.local_layers(psd, job) is None
    assert render.local_layers(psd, {**job, "hide": [1]}) == [b, c]


def test_local_composite_applies_opacity_inside_the_crop_rect():
    from psd2ui import render
    psd, (a, b, c) = _plain_psd()
    b.opacity = 128
    im = render._local(psd, {"hide": [], "show": [], "transparent": True, "crop": [10, 0, 40, 30]})
    assert im.size == (30, 30)
    assert im.getpixel((1, 5)) == (255, 0, 0, 255)  # a: x 2-11 -> crop x 0-1
    assert im.getpixel((2, 5))[3] == 0
    assert im.getpixel((4, 14)) == (255, 0, 0, 128)  # b: x 14-23 at half opacity


# ------------------------------------------------------------------ mapping prefill heuristics

def _g(gid, name, box, children):
    return {"type": "group", "id": gid, "name": name, "box": box, "children": children}


def _t(tid, content, box):
    return {"type": "text", "id": tid, "content": content, "box": box, "css": {"font-size": f"{box[3]}px"}}


def _i(iid, name, box, file=None):
    return {"type": "image", "id": iid, "name": name, "box": box, **({"file": file} if file else {})}


def _menu(gid, y=18):
    return _g(gid, "Menu", [40, y, 1840, 90], [_i(f"{gid}_logo", "logo", [40, y, 80, 80]),
                                              _t(f"{gid}_user", "FC USER1", [1700, y, 120, 20])])


def _rank_row(gid, y, bar_w):
    """Ranking row: rank, name, progress bar whose width depends on the score."""
    return _g(gid, "1", [200, y, 300 + bar_w, 60], [_t(f"{gid}r", "1", [200, y + 15, 20, 25]),
                                                    _t(f"{gid}n", "Team", [260, y + 15, 200, 30]),
                                                    _i(f"{gid}b", "bar", [500, y, bar_w, 56])])


def _units(tmp_path, *manifests):
    from PIL import Image
    import numpy as np
    (tmp_path / "assets").mkdir()
    Image.new("RGBA", (192, 108), (0, 0, 0, 190)).save(tmp_path / "assets/dim.png")
    Image.fromarray(np.random.default_rng(0).integers(0, 255, (108, 192, 4), np.uint8)).save(tmp_path / "assets/photo.png")
    (tmp_path / "spec.json").write_text('{"screens": []}')
    for m in manifests:
        (tmp_path / m["unit"]).mkdir()
        (tmp_path / m["unit"] / "manifest.json").write_text(json.dumps(
            {"size": [1920, 1080], "screen": m["unit"], "reference": "ref.png", **m}))


def test_prefill_guesses_roles_header_lists_and_dynamic_texts(tmp_path):
    rows = [_rank_row("g1", 300, 900), _rank_row("g2", 400, 700), _rank_row("g3", 500, 500), _rank_row("g4", 600, 300),
            _g("g5", "you", [200, 700, 1200, 80], [_t("g5r", "9", [200, 720, 20, 25]),  # highlighted: taller
                                                   _t("g5n", "Me", [260, 720, 200, 30]), _i("g5b", "bar", [500, 700, 900, 76])])]
    rules = [_i("dim", "Color Fill 1", [0, 0, 1920, 1080], "assets/dim.png"),
             _g("g20", "rules", [460, 160, 1000, 760], [_i("panel", "panel, remove-button", [460, 160, 1000, 760]),
                                                       _t("t21", "Thể lệ", [900, 180, 120, 50]),
                                                       _t("t22", "Rule one", [500, 300, 800, 40]),
                                                       _t("t23", "Rule two", [500, 360, 800, 40]),
                                                       _t("t24", "Rule three", [500, 420, 800, 40])])]
    _units(tmp_path,
           {"unit": "ev", "kind": "screen", "state_units": ["ev__rules", "ev__ok", "ev__spin", "ev__side"],
            "tree": [_menu("g10"), _i("rules_btn", "THỂ LỆ", [1540, 70, 120, 40]),
                     _g("g30", "Ranking", [200, 300, 1300, 480], rows), _t("t40", "Lượt chơi: 2", [100, 900, 200, 30])]},
           {"unit": "ev__rules", "kind": "state", "tree": rules},
           {"unit": "ev__ok", "kind": "state", "tree": [_g("g50", "box", [660, 340, 600, 400], [
               _i("okpanel", "nền", [660, 340, 600, 400]), _t("t51", "Nhận thưởng thành công", [700, 400, 500, 50]),
               _i("okbtn", "btn ok", [860, 640, 200, 60])])]},
           {"unit": "ev__spin", "kind": "state", "tree": [_i("sbg", "bg", [0, 0, 1920, 1080], "assets/photo.png"),
                                                          _menu("g60"), _t("t61", "x10", [900, 900, 60, 30])]},
           {"unit": "ev__side", "kind": "state", "tree": [_i("sidebox", "box", [1200, 200, 600, 600]),
                                                          _t("t71", "Side", [1250, 250, 100, 30])]})
    data = mapping.prefill(tmp_path)
    assert mapping.validate(tmp_path, data) == [] and "_prefilled" in data and data["background"] == "cover"
    u = data["units"]
    assert (u["ev"]["role"], u["ev"]["route"]) == ("screen", "/")
    assert (u["ev__rules"]["role"], u["ev__rules"]["component"]) == ("modal", "ModalRules")  # 4 texts: not an alert
    assert "`rules_btn`" in u["ev__rules"]["trigger"]                  # title 'Thể lệ' <- image 'THỂ LỆ'
    assert (u["ev__ok"]["role"], u["ev__ok"]["alert_type"]) == ("alert", "success")
    assert u["ev__spin"]["role"] == "tab"                              # own menu + photo backdrop
    assert u["ev__side"]["role"] == "tab"                              # panel off centre: an in-page state
    assert data["header"] == {"ev": "g10", "ev__spin": "g60"}
    assert data["lists"]["ev"] == [{"field": "ranking", "elements": ["g1", "g2", "g3", "g4"],
                                    "note": data["lists"]["ev"][0]["note"]}]
    assert [a["delay"] for a in data["animations"]["ev"].values()] == [0.0, 0.06, 0.12, 0.18]
    els = data["elements"]
    assert els["ev"]["g10_user"]["field"] == "user.name" and els["ev"]["t40"]["field"] == "luotChoi"
    assert els["ev"]["g1r"]["field"] == "ranking.value"
    assert "t61" in els["ev__spin"] and "t22" not in els.get("ev__rules", {})


def test_prefill_lists_need_regular_spacing_and_skip_navigation():
    uneven = [_rank_row("g1", 300, 900), _rank_row("g2", 400, 700), _rank_row("g3", 650, 500)]
    assert mapping._lists([_g("g9", "Ranking", [200, 300, 1300, 420], uneven)], []) == []
    tabs = [_g(f"m{i}", "tab", [200 + 300 * i, 30, 270, 57], [_t(f"mt{i}", "TAB", [250 + 300 * i, 40, 100, 26])])
            for i in range(4)]
    menu = _g("g8", "Top", [40, 18, 1840, 90], [_g("g7", "items", [200, 30, 1170, 57], tabs)])
    assert mapping._lists([menu], [menu]) == []                         # header items are navigation
    assert [k["id"] for _, items in mapping._lists([menu], []) for k in items] == ["m0", "m1", "m2", "m3"]
    grid = [_i(f"c{r}{c}", "card", [100 + 200 * c, 100 + 250 * r, 180, 230]) for r in range(2) for c in range(3)]
    assert [k["id"] for _, items in mapping._lists(grid, []) for k in items] == ["c00", "c01", "c02", "c10", "c11", "c12"]


def test_prefill_scroll_guesses_masks_scrollbars_lists_and_long_texts():
    rows = lambda gid, x, n, y0=300: [_g(f"{gid}r{i}", "row", [x, y0 + 80 * i, 800, 70],
                                         [_i(f"{gid}b{i}", "row bg", [x, y0 + 80 * i, 800, 70]),
                                          _t(f"{gid}t{i}", "24/10 19:12", [x + 20, y0 + 80 * i + 20, 150, 25])])
                                      for i in range(n)]
    masked = {**_g("g10", "Group 11", [400, 300, 800, 300], rows("m", 400, 4)), "psd": 10}
    page = {"unit": "ev", "kind": "screen", "tree": [
        masked,
        _g("g20", "table", [400, 650, 800, 300], rows("s", 400, 4, 650)),
        _i("track", "Rectangle 5", [1250, 650, 10, 300]), _i("thumb", "Rectangle 5 copy", [1250, 700, 10, 60]),
        _g("g30", "milestones", [100, 980, 1700, 60],
           [_i(f"ms{i}", "node", [100 + 240 * i, 980, 60, 60]) for i in range(8)])]}
    hist = {"unit": "ev__lich_su", "kind": "state", "tree": [
        _i("panel", "popup", [300, 100, 1300, 700]), _t("title", "Lịch sử", [850, 130, 200, 50]),
        _g("g40", "rows", [400, 250, 800, 390], rows("h", 400, 5, 250))]}
    rules = {"unit": "ev__the_le", "kind": "state", "tree": [
        _i("panel2", "popup", [300, 100, 1300, 700]),
        {**_t("t9", "Lorem ipsum dolor sit amet. " * 12, [400, 250, 1100, 400]),
         "css": {"font-size": "30px", "line-height": "40px"}}]}
    spec_layers = [{"id": 10, "name": "Group 11", "kind": "group", "visible": True, "mask": True, "children": [
        {"id": 11 + i, "name": "row", "kind": "pixel", "visible": True, "x": 400, "y": 300 + 80 * i, "w": 800, "h": 70}
        for i in range(5)]}]                                     # 5 rows behind a mask that shows 3.75
    roles = {"ev": {"role": "screen"}, "ev__lich_su": {"role": "modal"}, "ev__the_le": {"role": "modal"}}
    units = [page, hist, rules]
    for u in units:
        u["size"] = [1920, 1080]
    found = {u["unit"]: mapping._lists(u["tree"], []) for u in units}
    guesses, questions, bars = mapping._scroll_guesses(units, {10: spec_layers[0]}, roles, found)
    got = {(u, e["id"], e["axis"]) for u, es in guesses.items() for e in es}
    assert ("ev", "g10", "y") in got                         # the mask cuts its content
    assert ("ev", "g20", "y") in got                         # rows beside a track + shorter thumb
    assert ("ev__lich_su", "hr4", "y") in got                # a history list: its (last) item id = the list
    assert ("ev__the_le", "t9", "y") in got                  # rules text in a popup
    assert not any(e[1].startswith("ms") for e in got) and bars == []
    assert any(q.startswith("Is ms7 (list of 8 images) in ev scrollable (x)?") for q in questions)


def test_validate_checks_scroll_and_images(tmp_path):
    _units(tmp_path, {"unit": "a", "kind": "screen", "tree": [_g("g1", "list", [0, 0, 10, 10], [_i("i1", "x", [0, 0, 10, 10])]),
                                                             _t("t1", "Hi", [0, 20, 10, 10])]},
           {"unit": "p", "kind": "state", "tree": [_i("i2", "x", [0, 0, 10, 10])]})
    ok = {"units": {"a": {"role": "screen"}, "p": {"role": "modal"}},
          "scroll": {"a": [{"id": "g1", "axis": "y"}, {"id": "t1"}], "p": [{"id": "p", "axis": "x"}]},
          "images": {"a": {"i1": "content"}}}
    assert mapping.validate(tmp_path, ok) == []
    bad = {"units": {"a": {"role": "screen"}},
           "scroll": {"a": [{"id": "g9", "axis": "y"}, {"id": "t1", "axis": "z"}, {"id": "a"}], "zz": []},
           "images": {"a": {"t1": "content", "i1": "hero"}}}
    probs = mapping.validate(tmp_path, bad)
    assert "scroll: unknown unit 'zz'" in probs and "scroll.a: unknown element id 'g9'" in probs
    assert "scroll.a.t1: axis 'z' (y|x)" in probs
    assert any(p.startswith("scroll.a: the whole unit scrolls only in a popup") for p in probs)
    assert "images.a: 't1' is not an image of the unit (it is a text)" in probs
    assert "images.a.i1: 'hero' (content|decor)" in probs


def test_prefill_header_by_repeated_name_and_box_and_no_overwrite(tmp_path):
    bar = lambda gid: _g(gid, "Top", [0, 0, 1920, 100], [_i(f"{gid}l", "logo", [0, 0, 100, 100])])
    _units(tmp_path, {"unit": "a", "kind": "screen", "tree": [bar("g1")]},
           {"unit": "b", "kind": "screen", "tree": [bar("g2"), _t("t1", "Body", [100, 500, 200, 30])]})
    data = mapping.prefill(tmp_path)
    assert data["header"] == {"a": "g1", "b": "g2"}
    assert (data["units"]["b"]["role"], data["units"]["b"]["route"]) == ("page", "/b")
    req = tmp_path / "REQ.md"
    req.write_text("# Req")
    (tmp_path / "mapping.json").write_text('{"units": {}}')
    mapping.run(tmp_path, req, None, 0, log=lambda *_: None)
    assert (tmp_path / "mapping.json").read_text() == '{"units": {}}'
    assert "already exists, prefilled" not in (tmp_path / "MAPPING_TASK.md").read_text()
    (tmp_path / "mapping.json").unlink()
    mapping.run(tmp_path, req, None, 0, log=lambda *_: None)
    assert json.loads((tmp_path / "mapping.json").read_text())["header"] == {"a": "g1", "b": "g2"}
    assert "already exists, prefilled" in (tmp_path / "MAPPING_TASK.md").read_text()
    assert mapping.validate(tmp_path, {"background": "stretch"}) == ["background 'stretch' (cover|fit)"]


# ------------------------------------------------------------------ install

def test_install_updates_its_own_assets_and_never_the_projects(tmp_path):
    from psd2ui import cli
    out, proj = tmp_path / "design", tmp_path / "app"
    (out / "assets").mkdir(parents=True)
    img = proj / "public" / "images"
    img.mkdir(parents=True)
    (proj / "src").mkdir()
    (img / "bg.png").write_bytes(b"project's own")
    (out / "assets" / "bg.png").write_bytes(b"cut v1")
    (out / "assets" / "icon.png").write_bytes(b"icon v1")
    (out / "assets" / "old.png").write_bytes(b"old")
    assert cli.install_assets(out, img, proj, force=False) == ["bg.png"]
    assert (img / "bg.png").read_bytes() == b"project's own" and (img / "icon.png").read_bytes() == b"icon v1"
    # re-cut: icon changes, old disappears, a hand edit is protected
    (out / "assets" / "icon.png").write_bytes(b"icon v2")
    (out / "assets" / "old.png").unlink()
    (out / "assets" / "new.png").write_bytes(b"new")
    assert cli.install_assets(out, img, proj, force=False) == ["bg.png"]
    assert (img / "icon.png").read_bytes() == b"icon v2" and not (img / "old.png").exists()
    (img / "icon.png").write_bytes(b"hand edit")
    (out / "assets" / "icon.png").write_bytes(b"icon v3")
    assert "icon.png" in cli.install_assets(out, img, proj, force=False)
    # a stale file still referenced in src/ is kept
    (proj / "src" / "a.scss").write_text(".x { background: url(/images/new.png); }")
    (out / "assets" / "new.png").unlink()
    cli.install_assets(out, img, proj, force=False)
    assert (img / "new.png").exists()


# ------------------------------------------------------------------ rotated / skewed / warped text

class _TextLayer:
    """Minimal psd-tools type layer: one style run, pixels = the unrotated rect [ux, uy, uw, uh] drawn through
    the CSS matrix around the centre of what it covers."""
    kind, visible, clipping, opacity, name = "type", True, False, 255, "Let's Go"

    def __init__(self, layer_id, m=(1, 0, 0, 1), warp=None, rect=(100, 100, 120, 30)):
        import numpy as np
        from PIL import Image
        self.layer_id, self.warp, self.parent = layer_id, warp, None
        self.transform = (m[0] * 2, m[1] * 2, m[2] * 2, m[3] * 2, 0, 0)  # font size 10 x uniform scale 2
        ux, uy, uw, uh = rect
        cx, cy = ux + uw / 2, uy + uh / 2
        ys, xs = np.mgrid[0:400, 0:400] + 0.5
        det = m[0] * m[3] - m[1] * m[2]
        u = cx + (m[3] * (xs - cx) - m[2] * (ys - cy)) / det
        v = cy + (-m[1] * (xs - cx) + m[0] * (ys - cy)) / det
        a = ((u >= ux) & (u <= ux + uw) & (v >= uy) & (v <= uy + uh)).astype("uint8") * 255
        y0, y1 = np.nonzero(a.any(1))[0][[0, -1]]
        x0, x1 = np.nonzero(a.any(0))[0][[0, -1]]
        self.bbox = (int(x0), int(y0), int(x1) + 1, int(y1) + 1)
        crop = a[y0:y1 + 1, x0:x1 + 1]
        self._im = Image.merge("RGBA", [Image.fromarray(crop)] * 4)
        self.engine_dict = {"Editor": {"Text": "Let's Go\r"}, "StyleRun": {
            "RunArray": [{"StyleSheet": {"StyleSheetData": {"FontSize": 10, "Font": 0}}}], "RunLengthArray": [9]}}
        self.resource_dict = {"FontSet": [{"Name": "Arial-Bold"}]}

    def topil(self):
        return self._im

    def has_effects(self):
        return False

    def has_mask(self):
        return False

    def is_group(self):
        return False


def _plan_texts(*layers):
    root = type("Root", (list,), {"parent": None, "layer_id": 0})(layers)
    for l in layers:
        l.parent = root
    pl = plan.Planner.__new__(plan.Planner)
    pl.g_angle, pl.split, pl.used_names, pl.prefix, pl.fmt, pl.z, pl.frames = 0.0, {}, set(), "", "png", 0, {}
    scr = P.Screen("s", "s", 0, 0, 400, 400, None)
    unit = {"states": [], "hidden_skipped": [], "jobs": [], "svgs": []}
    return pl.plan_children(list(layers), scr, set(), unit, None, None, False), unit


def test_warped_text_is_an_image_rotated_text_gets_a_transform_tiny_stays_plain():
    import math
    from types import SimpleNamespace as NS
    r = math.radians(10)
    rot = (math.cos(r), math.sin(r), -math.sin(r), math.cos(r))
    tiny = (math.cos(0.004), math.sin(0.004), -math.sin(0.004), math.cos(0.004))  # 0.23°
    arc = {b"warpStyle": NS(enum=b"warpArc"), b"warpValue": 50.2}
    flat = {b"warpStyle": NS(enum=b"warpArc"), b"warpValue": 0.0}  # arc with no bend distorts nothing
    nodes, unit = _plan_texts(_TextLayer(1, warp=arc, rect=(10, 10, 120, 30)),
                              _TextLayer(2, rot, rect=(10, 200, 120, 30)),
                              _TextLayer(3, (1, 0, -0.285, 1), warp=flat, rect=(200, 10, 120, 30)),
                              _TextLayer(4, tiny, rect=(200, 200, 120, 30)))
    by_psd = {n["psd"] if isinstance(n["psd"], int) else n["psd"][0]: n for n in nodes}
    warped = by_psd[1]
    assert warped["type"] == "image" and warped["text_baked"] and warped["content"] == "Let's Go"
    assert warped["warp"] == {"style": "arc", "bend": 50.2} and warped["id"] == "text_let_s_go"
    assert [j for j in unit["jobs"] if j["node"] == warped["id"]][0]["show"] == [1]  # cut with its text visible
    rotated, skewed, plain = by_psd[2], by_psd[3], by_psd[4]
    assert rotated["type"] == "text" and rotated["transform"]["rotation_deg"] == 10.0
    assert rotated["css"]["transform"].startswith("matrix(0.98481, 0.17365, -0.17365, 0.98481")
    fx, fy, fw, fh = rotated["transform"]["box"]  # the unrotated ink box is recovered from the rotated pixels
    assert abs(fx - 10) <= 1 and abs(fy - 200) <= 1 and abs(fw - 120) <= 1.5 and abs(fh - 30) <= 1.5
    assert rotated["box"][3] > 45  # the manifest box stays the rotated (axis-aligned) ink box
    assert skewed["type"] == "text" and skewed["transform"]["skew_deg"] == pytest.approx(-15.91, abs=0.01)
    assert plain["type"] == "text" and "transform" not in plain and "transform" not in plain["css"]


def test_draft_places_rotated_text_unrotated_and_turns_it_around_the_ink_centre():
    from psd2ui import draft
    n = {"type": "text", "id": "t2", "psd": 2, "z": 1, "box": [0, 180, 140, 60], "content": "Let's Go",
         "font_postscript": "Arial-Bold", "css": {"font-size": "20px", "line-height": "24px", "color": "#fff",
                                                  "transform": "matrix(0.985, 0.174, -0.174, 0.985, 0, 0)"},
         "transform": {"matrix": [0.985, 0.174, -0.174, 0.985], "origin": [70, 215], "box": [10, 200, 120, 30]}}
    img = {"type": "image", "id": "badge", "z": 2, "file": "assets/badge.png", "box": [300, 300, 20, 20]}
    group = {"type": "group", "id": "g1", "name": "card", "box": [0, 180, 320, 140], "children": [n, img]}
    html, css, _ = draft.build({"size": [400, 400], "tree": [group]}, {}, {}, "u")
    rules = css.split("\n")
    rule = next(r for r in rules if r.startswith(".text-"))
    box, _ = draft.line_box(n, {})  # no font file: line box centred on the unrotated ink box
    assert box[:2] == [10, pytest.approx(215 - 12)]
    assert "position" not in rule and "matrix(0.985, 0.174, -0.174, 0.985, 0, 0)" in rule  # first in its group
    assert "transform-origin: 60px 12px" in rule  # the ink centre, in the element's own box
    # siblings keep their place in the group: 73 px under the text's line box, 290 px to the right
    assert "gap: 73px;" in next(r for r in rules if r.startswith(".card "))
    assert "margin-left: 290px;" in next(r for r in rules if r.startswith(".badge "))


def test_text_check_measures_rotated_text_in_its_frame_and_flags_pivot_and_missing_transform():
    m = [0.985, 0.174, -0.174, 0.985]
    t = {"psd": 2, "content": "Let's Go", "box": [10, 200, 120, 30], "size": 20.0, "color": None, "family": "",
         "align": "left", "matrix": m, "origin": [70, 215]}
    d = {"text": "Let's Go", "psd": "2", "x": 10, "y": 200, "w": 120, "h": 30, "depth": 3, "fontSize": 20.0,
         "fontFamily": "Arial", "fontWeight": "700", "color": "rgb(255, 255, 255)", "fill": None,
         "matrix": m, "origin": [70, 215]}
    assert compare.text_check([t], [d], 4)[0]["issues"] == []
    # same unrotated spot, but turned around a pivot 60px off: the ink lands elsewhere
    issues = compare.text_check([t], [dict(d, origin=[10, 215])], 4)[0]["issues"]
    assert any("offset" in i for i in issues)
    issues = compare.text_check([t], [dict(d, matrix=None, origin=None)], 4)[0]["issues"]
    assert any("no CSS transform" in i for i in issues)
    plain = {k: v for k, v in t.items() if k not in ("matrix", "origin")}
    assert any("unexpected CSS transform" in i for i in compare.text_check([plain], [d], 4)[0]["issues"])


# ------------------------------------------------------------------ verify DIR --unit: derived inputs

def _verify_design(tmp_path):
    btn = {"type": "image", "id": "btn", "name": "THỂ LỆ", "file": "assets/btn.png", "box": [1500, 50, 120, 40]}
    tab = {"type": "text", "id": "t5", "psd": 5, "content": "Dự Đoán", "box": [700, 300, 100, 30]}
    manifests = {
        "s": {"kind": "screen", "screen": "s", "size": [1920, 1080], "state_units": ["p", "x"],
              "tree": [{"type": "group", "id": "g1", "box": [0, 0, 1920, 100], "children": [btn]}]},
        "p": {"kind": "state", "screen": "s", "size": [1920, 1080], "state_units": ["tab"], "tree": [tab]},
        "tab": {"kind": "state", "screen": "s", "size": [1920, 1080], "tree": []},
        "x": {"kind": "state", "screen": "s", "size": [1920, 1080], "tree": []},
    }
    mp = {"units": {"s": {"role": "screen", "route": "/"},
                    "p": {"role": "modal", "component": "ModalRules", "trigger": "click 'THỂ LỆ' (`btn` in s)"},
                    "tab": {"role": "tab", "trigger": "click “Dự Đoán” (`t5` in p)"}}}
    ldir = tmp_path / "s" / "layout"
    ldir.mkdir(parents=True)
    (ldir / "layout.css").write_text(".menu .rules:hover { background: url('assets/btn.png'); }\n.other { color: red; }")
    return manifests, mp


def test_verify_plan_puts_popups_on_their_screen_route_and_opens_them_top_down(tmp_path):
    from psd2ui import compare
    manifests, mp = _verify_design(tmp_path)
    s = compare.unit_plan(tmp_path, "s", mp, manifests)
    assert (s["route"], s["selector"], s["isolate"], s["opens"], s["skip"]) == ("/", None, False, [], None)
    assert s["ref"] == tmp_path / "s" / "reference.png" and s["out"] == tmp_path / "verify" / "s"
    p = compare.unit_plan(tmp_path, "p", mp, manifests)
    assert (p["route"], p["selector"], p["isolate"]) == ("/", ".ReactModal__Overlay", True)
    [step] = p["opens"]
    assert step["target"] == {"text": "THỂ LỆ", "files": ["btn.png"], "cls": ["rules"], "box": [1500, 50, 120, 40],
                              "stage": [1920, 1080], "frame": ["#main-body", ".stage"]}
    # a tab inside the popup: open the popup first, then click the tab, measured inside the popup's layer
    t = compare.unit_plan(tmp_path, "tab", mp, manifests)
    assert [o["unit"] for o in t["opens"]] == ["p", "tab"] and t["selector"] == ".ReactModal__Overlay"
    assert t["opens"][1]["target"]["frame"] == [".ReactModal__Overlay"] and t["opens"][1]["target"]["text"] == "Dự Đoán"
    # alerts are captured on the sweetalert container; hidden states with no trigger cannot be opened
    mp["units"]["p"]["role"] = "alert"
    assert compare.unit_plan(tmp_path, "p", mp, manifests)["selector"] == ".swal2-container"
    x = compare.unit_plan(tmp_path, "x", mp, manifests)
    assert x["route"] == "/" and x["opens"] == [] and "no mapping.json entry" in x["skip"]
    del mp["units"]["s"]["route"]
    assert compare.unit_plan(tmp_path, "p", mp, manifests)["route"] is None


def test_verify_explicit_flags_override_the_derived_plan(tmp_path):
    from psd2ui import compare
    manifests, mp = _verify_design(tmp_path)
    plan = compare.unit_plan(tmp_path, "p", mp, manifests)
    same = compare.override(plan, ref=None, selector=None, clicks=[], isolate=None)
    assert same == plan
    o = compare.override(plan, selector=".swal2-popup", clicks=["#open"], isolate=False, route="/rules")
    assert (o["selector"], o["clicks"], o["isolate"], o["route"], o["opens"]) == (".swal2-popup", ["#open"], False,
                                                                                  "/rules", [])
    x = compare.unit_plan(tmp_path, "x", mp, manifests)
    assert compare.override(x, clicks=["#tab-x"])["skip"] is None   # --click opens what the mapping cannot


@pytest.mark.parametrize("trigger,expected", [
    ("click 'THỂ LỆ' (`the_le` in fix_1308)", {"text": "THỂ LỆ", "id": "the_le", "unit": "fix_1308", "route": None}),
    ("click “Nhận quà”", {"text": "Nhận quà", "id": None, "unit": None, "route": None}),
    ("tab `g12`", {"text": None, "id": "g12", "unit": None, "route": None}),
    ("click the Danh sách quà icon (bday_ds_qua) on /spin",
     {"text": None, "id": "bday_ds_qua", "unit": None, "route": "/spin"}),
    (None, {"text": None, "id": None, "unit": None, "route": None}),
])
def test_verify_parse_trigger(trigger, expected):
    from psd2ui import compare
    assert compare.parse_trigger(trigger) == expected


def test_verify_page_url_appends_the_route_to_the_app_root():
    from psd2ui import compare
    assert compare.page_url("http://localhost:5173", "/") == "http://localhost:5173/"
    assert compare.page_url("http://localhost:5173/event/", "/ranking") == "http://localhost:5173/event/ranking"
    assert compare.page_url("http://localhost:5173/x?y=1", None) == "http://localhost:5173/x?y=1"


def test_popup_in_a_popup_folder_opens_on_its_own_and_open_steps_replace_triggers(tmp_path):
    from psd2ui import compare
    manifests, mp = _verify_design(tmp_path)
    # "tab" is a second popup drawn inside popup p's PSD folder: the app opens it directly, not through p
    mp["units"]["tab"] = {"role": "modal", "trigger": "click 'THỂ LỆ' (`btn` in s)"}
    t = compare.unit_plan(tmp_path, "tab", mp, manifests)
    assert [o["unit"] for o in t["opens"]] == ["tab"] and t["route"] == "/"
    # a trigger that names its page wins over the PSD nesting
    mp["units"]["tab"]["trigger"] = "click the rules icon (btn) on /spin"
    assert compare.unit_plan(tmp_path, "tab", mp, manifests)["route"] == "/spin"
    # explicit open steps: no resolution, no skip
    mp["units"]["x"] = {"role": "tab", "open": {"route": "/story", "steps": [{"click": "[data-testid=next]", "times": 3}]}}
    x = compare.unit_plan(tmp_path, "x", mp, manifests)
    assert (x["route"], x["opens"], x["skip"], x["clicks"]) == ("/story", [], None, [{"click": "[data-testid=next]", "times": 3}])
    assert compare.step_text(x["clicks"][0]) == "[data-testid=next] x3"


def test_popup_frame_is_the_centred_px2res_stage():
    from psd2ui import compare
    assert compare.popup_frame(1920, 1080, 1920, 1080) == [0, 0, 1920, 1080]
    assert compare.popup_frame(2560, 1080, 1920, 1080) == [320, 0, 1920, 1080]
    assert compare.popup_frame(1024, 768, 1920, 1080) == [0, 96, 1024, 576]


def test_mapped_data_texts_showing_other_content_are_noted_not_reported():
    from psd2ui import compare
    t = {"psd": 7, "content": "Lorem Ipsum", "box": [10, 10, 100, 20], "size": 20.0, "color": None,
         "family": "Arial", "align": "left"}
    targets = compare.mark_dynamic(([t], []), {"elements": {"u": {"t7": {"field": "reward.name"}}}}, "u")
    [row] = compare.text_check(targets[0], [_dom_text("1000 Đá Quý", 10, 10, 100, 20)], 4)
    assert row["issues"] == [] and "reward.name" in row["note"]
    plain = dict(t, dynamic=None)
    assert compare.text_check([plain], [], 4)[0]["issues"] == ["NOT FOUND in page"]


def test_isolated_popup_viewports_skip_page_stage_and_background_checks(tmp_path):
    import numpy as np
    from PIL import Image
    from psd2ui import compare
    ref = Image.new("RGB", (1920, 1080))
    black = Image.fromarray(np.zeros((1080, 2560, 3), np.uint8))
    cap = {"viewport": (2560, 1080), "rect": [320, 0, 1920, 1080], "scroll": [2560, 1080], "full": black,
           "stage": ref, "texts": [], "images": [], "isolated": True}
    [row] = compare.viewport_check(ref, [], [], ([], []), [cap], tmp_path, threshold=40, tol=4)
    assert row["issues"] == [] and row["notes"] == []
    [page] = compare.viewport_check(ref, [], [], ([], []), [dict(cap, isolated=False)], tmp_path, threshold=40, tol=4)
    assert any("does not cover" in i for i in page["issues"])


def test_empty_black_reference_area_is_not_counted():
    import numpy as np
    from PIL import Image
    from psd2ui import compare
    a = np.zeros((100, 200, 3), np.uint8)
    a[:, 150:] = 200                                   # the unit's own art on a quarter of the stage
    m = compare.empty_mask(Image.fromarray(a))
    assert m is not None and abs(m.mean() - 0.75) < 1e-6
    assert compare.empty_mask(Image.new("RGB", (200, 100), "white")) is None


def test_viewport_rows_list_only_problems_that_size_adds(tmp_path):
    from PIL import Image
    from psd2ui import compare
    ref = Image.new("RGB", (1920, 1080), "white")
    regions = [{"id": "a", "name": "a", "box": [10, 10, 50, 50], "file": "a.png"},
               {"id": "b", "name": "b", "box": [100, 10, 50, 50], "file": "b.png"}]
    base_images = compare.image_check(regions, [{"file": "a.png", "cls": "x", "x": 10, "y": 10, "w": 50, "h": 50}])
    cap = {"viewport": (1366, 768), "rect": [0, 0, 1366, 768.375], "scroll": [1366, 768], "full": ref,
           "stage": ref, "texts": [], "isolated": False,
           "images": [{"file": "a.png", "cls": "x", "x": 30 * 0.7115, "y": 10 * 0.7115, "w": 50 * 0.7115, "h": 50 * 0.7115}]}
    [row] = compare.viewport_check(ref, [], base_images, ([], regions), [cap], tmp_path, threshold=40, tol=4)
    assert [r["id"] for r in row["images"]] == ["a"]   # b was already missing at 1920x1080: not repeated


def test_build_units_frame_popups_by_default_manual_skips_them(tmp_path):
    import json
    from psd2ui import cli
    for u, states in (("s", ["pop", "tab"]), ("pop", ["pop_tab"]), ("tab", []), ("pop_tab", [])):
        (tmp_path / u).mkdir()
        (tmp_path / u / "manifest.json").write_text(json.dumps({"state_units": states}))
    mp = {"units": {"s": {"role": "screen"}, "pop": {"role": "modal", "component": "ModalRules"},
                    "tab": {"role": "tab"}}}
    assert cli.build_units(tmp_path, None, mp) == ["pop", "s", "tab"]   # frame: the popup, not the state inside it
    manual = {**mp, "popups": "manual"}
    assert cli.build_units(tmp_path, None, manual) == ["s", "tab"]      # the popup and the tab inside it
    assert cli.build_units(tmp_path, ["pop"], manual) == ["pop"]        # named explicitly: built


def test_split_guesses_pick_item_pieces_and_data_texts_inside_merged_images():
    from psd2ui import mapping as M
    idx = {1: {"id": 1, "name": "card", "kind": "group", "visible": True, "x": 0, "y": 0, "w": 400, "h": 400,
               "children": [
                   {"id": 2, "name": "925000021", "kind": "smartobject", "visible": True, "x": 10, "y": 10, "w": 80, "h": 80},
                   {"id": 3, "name": "h2h_badge_5_0", "kind": "smartobject", "visible": True, "x": 100, "y": 10, "w": 70, "h": 70},
                   {"id": 4, "name": "365", "kind": "text", "visible": True, "x": 10, "y": 200, "w": 90, "h": 40,
                    "text": {"content": "365"}},
                   {"id": 5, "name": "frame", "kind": "shape", "visible": True, "x": 0, "y": 0, "w": 400, "h": 400},
                   {"id": 6, "name": "gift icon", "kind": "smartobject", "visible": False, "x": 0, "y": 0, "w": 9, "h": 9}]}}
    units = [{"unit": "u", "tree": [{"type": "image", "id": "card", "psd": [1], "box": [0, 0, 400, 400]}]}]
    got = {x["id"]: x["name"] for x in M._split_guesses(units, idx)}
    assert got == {2: "item", 3: "h2h_badge_5_0", 4: "item"}   # the frame and the hidden layer stay merged


# ------------------------------------------------------------------ popup frames (popups: frame)

def _txt(tid, content, box, color="#ffff18", size=60.0):
    return {"type": "text", "id": tid, "psd": int(tid[1:]), "content": content, "box": box,
            "font_postscript": "Baloo-Bold",
            "css": {"font-size": f"{size}px", "line-height": f"{size * 1.1}px", "color": color, "text-align": "center"}}


def _popup_design(tmp_path):
    """Three large modals (one frame size), a normal modal and an alert, frames cut with popup_close/popup_button."""
    def frame(n, box, close_box, btn_box, base):
        return [_i(f"panel{n}", "popup", box, f"assets/panel{n}.png") | {"psd": [base]},
                _i(f"x{n}", "x", close_box, f"assets/x{n}.png") | {"psd": [base + 1]},
                _i(f"btn{n}", "btn nhan qua", btn_box, f"assets/btn{n}.png") | {"psd": [base + 2]}]
    big = ([160, 100, 1600, 880], [1700, 110, 80, 80], [710, 930, 500, 100])
    units = {
        "ev__rules": [_i("dim", "Rectangle", [0, 0, 1920, 1080], "assets/dim.png"), *frame(1, *big, 10),
                      _txt("t13", "Thể lệ", [900, 150, 120, 60])],
        "ev__hist": [*frame(2, *big, 20), _txt("t23", "Lịch sử", [880, 152, 160, 60]),
                     _txt("t24", "row", [400, 320, 1100, 400], "#ffffff", 40.0)],
        "ev__list": [*frame(3, *big, 30), _txt("t33", "Danh sách", [300, 150, 300, 60]),
                     _i("item", "quà", [400, 300, 1100, 500], "assets/item.png")],
        "ev__miss": [*frame(4, [260, 160, 1400, 760], [1600, 150, 80, 80], [710, 870, 500, 100], 40),
                     _txt("t43", "Nhiệm vụ", [880, 210, 160, 60]), _i("task", "row", [460, 330, 1000, 300],
                                                                       "assets/task.png")],
        "ev__ok": [*frame(5, [260, 180, 1400, 760], [1600, 170, 80, 80], [710, 890, 500, 100], 50),
                   _txt("t53", "Chúc mừng", [860, 230, 200, 60]),
                   _g("g56", "quà", [700, 360, 300, 350], [_i("card", "card", [700, 360, 300, 300], "assets/card.png"),
                                                           _txt("t57", "Tên", [700, 670, 300, 40], "#ffffff", 40.0)])]}
    for u, tree in units.items():
        (tmp_path / u).mkdir()
        (tmp_path / u / "manifest.json").write_text(json.dumps({"unit": u, "size": [1920, 1080], "tree": tree}))
    split = [{"id": b + k, "name": n} for b in (10, 20, 30, 40, 50) for k, n in ((1, "popup_close"), (2, "popup_button"))]
    mp = {"units": {"ev__rules": {"role": "modal", "component": "ModalRules", "size": "large"},
                    "ev__hist": {"role": "modal", "component": "ModalHistory", "size": "large"},
                    "ev__list": {"role": "modal", "component": "ModalList", "size": "large"},
                    "ev__miss": {"role": "modal", "component": "ModalMissions", "size": "normal"},
                    "ev__ok": {"role": "alert", "component": "AlertOk", "alert_type": "success"}},
          "split": split}
    return mp, popup.prepare(tmp_path, mp, {}, log=lambda m: None)


def test_popup_size_classes_by_frame_area_hints_and_one_size():
    panels = {"rules": (1617, 855), "hist": (1617, 855), "miss": (1439, 761), "ok": (1439, 761), "dl": (1229, 649),
              "odd": (1300, 700)}
    roles = {"rules": "modal", "hist": "modal", "miss": "modal", "ok": "alert", "dl": "modal", "odd": "modal"}
    got = {u: s for u, (s, _) in popup.classify(panels, roles, {"dl": "tai hinh", "odd": "huong dan"}).items()}
    # the two most used sizes are the classes; a smaller odd frame goes to the nearer one; a rules/guide name wins
    assert got == {"rules": "large", "hist": "large", "miss": "normal", "dl": "normal", "odd": "large"}
    assert "ok" not in got                                               # alerts have no size
    one = popup.classify({"a": (1400, 760), "b": (1420, 770)}, {"a": "modal", "b": "modal"}, {"a": "the le"})
    assert {u: s for u, (s, _) in one.items()} == {"a": "normal", "b": "normal"}   # one frame size: all normal


def test_popup_frame_splits_cut_close_and_button_out_of_the_frame_image():
    idx = {1: {"id": 1, "name": "popup", "kind": "smartobject", "w": 1600, "h": 880},
           2: {"id": 2, "name": "x", "kind": "smartobject", "w": 80, "h": 80},
           3: {"id": 3, "name": "btn nhan qua", "kind": "smartobject", "w": 500, "h": 100},
           4: {"id": 4, "name": "scroll", "kind": "group"}}
    units = [{"unit": "p", "size": [1920, 1080], "tree": [_i("f", "popup, x, btn nhan qua, scroll", [160, 100, 1600, 880])
                                                          | {"psd": [1, 2, 3, 4]}]},
             {"unit": "s", "size": [1920, 1080], "tree": [_i("g", "page art", [0, 0, 900, 900]) | {"psd": [1, 2]}]}]
    got = popup.frame_splits(units, {"p": "modal", "s": "screen"}, idx)
    assert [(s["id"], s["name"]) for s in got] == [(2, "popup_close"), (3, "popup_button")]  # panel + scroll stay


def test_popup_parts_find_panel_close_button_title_and_content():
    tree = [_i("dim", "Rectangle", [0, 0, 1920, 1080], "assets/dim.png"),
            _i("panel", "nền popup, x", [220, 200, 1420, 830], "assets/p.png"),
            _txt("t3", "Chúc mừng", [700, 290, 500, 70]),
            _i("cake", "4", [560, 460, 320, 380], "assets/c.png"),
            _txt("t5", "Hôm nay", [600, 300, 100, 30], size=30.0),
            _g("g6", "btn nhan qua", [700, 870, 480, 115], [_i("b", "Group 10", [700, 870, 480, 115], "assets/b.png"),
                                                            _txt("t7", "Nhận Quà", [800, 900, 260, 60])])]
    p = popup.parts({"size": [1920, 1080], "tree": tree}, {})
    assert p["panel"]["id"] == "panel" and [n["id"] for n in p["dims"]] == ["dim"]   # the dim is not the frame
    assert p["close"] is None                                     # baked into 'nền popup, x': no split, no close
    assert (p["button"]["id"], p["button_image"]["id"], p["button_text"]["content"]) == ("g6", "b", "Nhận Quà")
    assert p["title"]["id"] == "t3"                               # topmost text of the top band
    assert [n["id"] for n in p["content"]] == ["t3", "cake", "t5"]  # title leaves only when the theme shows it


def test_popup_theme_from_representatives_with_content_areas(tmp_path):
    _, data = _popup_design(tmp_path)
    th, u = data["theme"], data["units"]
    assert {c: t["rep"] for c, t in th.items()} == {"large": "ev__rules", "normal": "ev__miss", "alert": "ev__ok"}
    assert th["large"]["frame"]["file"] == "assets/panel1.png" and th["large"]["frame"]["offset"] == [0.0, 0.0]
    assert th["large"]["close"]["box"] == [1540, 10, 80, 80] and th["large"]["button"]["box"] == [550, 830, 500, 100]
    # Lịch sử: same style, 2 px lower -> the theme title; its rows make the large content area
    assert u["ev__hist"]["title"]["themed"] and any("title drawn" in n for n in u["ev__hist"]["notes"])
    assert th["large"]["area_from"].endswith("ev__hist") and not u["ev__hist"]["outside"]
    assert u["ev__rules"]["area"] == th["large"]["area"] and u["ev__rules"]["count"] == 0
    # Danh sách: its left-aligned title stays content, beyond the class content area: listed, not overridden
    assert not u["ev__list"]["title"]["themed"] and "placed differently" in u["ev__list"]["title"]["why"]
    assert u["ev__list"]["outside"] and u["ev__list"]["area"] == th["large"]["area"] and "t33" not in u["ev__list"]["exclude"]
    assert "adapt this popup by hand" in (tmp_path / popup.REPORT_FILE).read_text()
    # frame / close / button / dim never become content; the frame of another popup is aliased to the theme file
    assert {"panel2", "x2", "btn2", "t23"} <= set(u["ev__hist"]["exclude"])
    texts, regions = popup.alias_targets(([], [{"id": "panel2", "file": "panel2.png", "box": [0, 0, 1, 1]},
                                               {"id": "dim", "file": "dim.png", "box": [0, 0, 1920, 1080]}]),
                                         u["ev__hist"] | {"dims": ["dim"]}, th)
    assert [(r["id"], r["file"]) for r in regions] == [("panel2", "panel1.png")]
    assert (tmp_path / popup.REPORT_FILE).read_text().count("| ev__") == 5


def test_popup_button_label_drawn_over_the_cut_button_art_is_the_button_text():
    tree = [_i("panel", "bg", [300, 200, 1300, 650], "assets/p.png"),
            _i("btn", "Rectangle 505", [800, 800, 300, 80], "assets/b.png") | {"psd": [9]},
            _txt("t2", "XÁC NHẬN", [860, 815, 180, 45]), _txt("t3", "Nội dung", [700, 500, 500, 40], "#fff", 30.0)]
    p = popup.parts({"size": [1920, 1080], "tree": tree}, {9: "popup_button"})
    assert p["button_text"]["id"] == "t2" and [n["id"] for n in p["content"]] == ["t3"]


def test_popup_content_keeps_its_place_relative_to_the_frame_centre(tmp_path):
    _, data = _popup_design(tmp_path)
    a = data["units"]["ev__ok"]
    # alert content area = the union of its content relative to its own panel; origin = where it starts on stage
    assert a["area"][:2] == [440.0, 180.0] and a["origin"] == [700.0, 360.0]


def test_popup_theme_rules_lay_the_frame_out_as_a_padded_flex_column(tmp_path):
    _, data = _popup_design(tmp_path)
    rules = {"/".join(r["path"]): r["decls"] for r in popup.theme_rules(data["theme"])}
    t = data["theme"]["normal"]
    ax, ay, aw, ah = t["area"]
    frame = rules[".ReactModal__Content"]
    top = t["title"]["box"][1]
    # padding = the content area's insets (top: the title, the first flow element)
    assert frame["padding"] == " ".join(popup._px(v) for v in (top, 1400 - ax - aw, 760 - ay - ah, ax))
    assert (frame["width"], frame["height"], frame["min-height"]) == ("1400px", "760px", None)
    assert frame["background"] == "url('assets/panel4.png') center / 100% 100% no-repeat"
    assert frame["border"] is None and frame["border-radius"] is None
    assert frame["overflow"] == "visible"                                  # its close sticks out of the frame
    title = rules[".ReactModal__Content/.modal-description"]
    lh = t["title"]["box"][3]
    assert title["height"] == popup._px(lh) and title["margin"].startswith(f"0 0 {popup._px(ay - top - lh)} ")
    assert title["position"] is None and title["width"] is None          # in flow, stretched
    text = rules[".ReactModal__Content/.modal-description/?.modal-title"]
    assert (text["font-size"], text["color"], text["text-transform"]) == ("60.0px", "#ffff18", "none")
    assert rules[".ReactModal__Content/.modal-content"] == {"flex": "1", "min-height": "0", "padding": "0",
                                                            "position": "relative"}
    row = rules[".ReactModal__Content/.modal-button"]
    assert (row["position"], row["left"], row["top"]) == ("absolute", "450px", "710px")
    assert rules[".ReactModal__Content/.modal-button/button"]["font-size"] == "0"   # label baked into the art
    close = rules[".ReactModal__Content/.close"]
    assert (close["top"], close["right"], close["left"]) == ("-10px", "-20px", None)
    # large: only what differs from the normal frame; equal values are deleted so they come from the normal rules
    large = rules[".ReactModal__Content/&.modal-large"]
    assert large["width"] == "1600px" and large["overflow"] is None       # visible like the normal frame
    assert large["position"] is None and large["border"] is None
    assert rules[".ReactModal__Content/&.modal-large/.modal-button/button"]["background"].startswith("url('assets/btn1")
    assert all(v is None for v in rules[".ReactModal__Content/&.modal-large/.modal-description/?.modal-title"].values())
    # alerts: wherever the project nests .swal2-popup; title text on the one .swal2-title element
    assert rules[".swal2-popup/.swal2-title"]["font-family"] and rules[".swal2-popup/.swal2-title"]["padding"] == "0"
    assert rules[".swal2-popup/.swal2-actions/.swal2-confirm"]["box-shadow"] == "none"
    assert rules[".swal2-popup/.swal2-close"]["font-size"] == "0"


_BASE_SCSS = """.swal2-container.swal2-backdrop-show {
  .swal2-popup {
    display: flex;
  }
}
.swal2-container.swal2-center {
  .swal2-popup {
    @include px2res(width, 1229);
    @include px2res(min-height, 649);
    @include px2res(padding, 0, 20, 20, 20, !important);
    background: url(/images/bg_modal.png); // old frame
    background-size: 100% 100%;
    /* keep { me } */
    .swal2-title {
      @include px2res(font-size, 50);
      line-height: 1em;
      @include px2res(line-height, 50);
      background-image: -webkit-linear-gradient(
        -90deg,
        #015eea 0%,
        #00c0fa 100%
      );
      @include px2res(border, 3, "solid", #{#6bd995});
      &:hover { color: red; }
    }
  }
}
.ReactModal__Content {
  @include px2res(width, 1200);
  &.modal-large { @include px2res(width, 1456); }
  .close { right: 0; }
}
"""


def _scss_render(prop, value, important):
    return react.scss_decl(prop, value, important)


def test_scss_editor_replaces_adds_and_deletes_in_the_existing_blocks():
    from psd2ui import scss
    rules = [scss.Rule([".swal2-popup"], {"width": "965px", "min-height": None, "padding": "10px 0 0 5px",
                                         "background": "url('assets/f.png') center / 100% 100% no-repeat",
                                         "height": "485px"}),
             scss.Rule([".swal2-popup", ".swal2-title"], {"line-height": "55px", "background": None, "border": None,
                                                         "color": "#000"}),
             scss.Rule([".swal2-popup", ".swal2-actions", ".swal2-confirm"], {"width": "100%", "margin": None}),
             scss.Rule([".ReactModal__Content", "&.modal-large", ".close"], {"right": "16px"}),
             scss.Rule([".ReactModal__Content", ".modal-title"], {"margin": None}, create=False)]
    text, changed, created = scss.apply(_BASE_SCSS, rules, _scss_render)
    popup_block = text.split(".swal2-container.swal2-center {")[1]
    assert "@include px2res(width, 965);" in popup_block and "1229" not in text     # in place, in the biggest block
    assert "min-height" not in text and "background-size" not in text
    assert '@include px2res(padding, 10, 0, 0, 5, "!important");' in text           # keeps the base's !important
    assert "background: url(/images/f.png) center / 100% 100% no-repeat; // old frame" in text
    assert "/* keep { me } */" in text and "&:hover { color: red; }" in text and "display: flex;" in text
    title = text.split(".swal2-title {")[1].split("&:hover")[0]
    assert title.count("line-height") == 1 and "@include px2res(line-height, 55);" in title
    assert "gradient" not in text and "#6bd995" not in text and "color: #000;" in title
    # a missing element gets one nested block in its parent, never a new top-level selector chain
    assert ".swal2-actions .swal2-confirm {\n      width: 100%;\n    }" in popup_block
    assert "@include px2res(right, 16);" in text.split("&.modal-large {")[1].split("\n  .close")[0]
    assert created == 2 and changed == 13
    again, changed2, created2 = scss.apply(text, rules, _scss_render)
    assert again == text and (changed2, created2) == (0, 0)                         # idempotent


def test_scss_editor_keeps_a_hand_expanded_value_with_its_widescreen_twin():
    from psd2ui import scss
    base = ".a {\n  color: red;\n  .b { top: 0; }\n}\n"
    rule = [scss.Rule([".a"], {"text-shadow": "2px 2px 0 rgba(0, 0, 0, 0.5)"})]
    once, _, _ = scss.apply(base, rule, _scss_render)
    assert once.index("@include widescreen") < once.index(".b {")
    twice, n, _ = scss.apply(once, rule, _scss_render)
    assert twice == once and n == 0
    gone, _, _ = scss.apply(once, [scss.Rule([".a"], {"text-shadow": None})], _scss_render)
    assert gone == base


def test_popup_theme_install_edits_the_project_base_rules(tmp_path):
    _, data = _popup_design(tmp_path)
    f = tmp_path / "_modal.scss"
    f.write_text(_BASE_SCSS + "\n// psd2ui:modal-theme begin\n.x { a: b; }\n// psd2ui:modal-theme end\n")
    assert popup.remove_block(f, popup.THEME_BLOCK)
    theme = {"stage": [1920, 1080], "rules": popup.theme_rules(data["theme"])}
    changed, created = popup.apply_theme(f, theme)
    text = f.read_text()
    assert changed > 0 and "psd2ui:" not in text and text.count(".ReactModal__Content {") == 1
    assert text.count(".swal2-popup {") == 2                                         # no new chains
    assert "@include px2res(width, 1400);" in text.split(".ReactModal__Content {")[1]
    assert popup.apply_theme(f, theme) == (0, 0) and f.read_text() == text


def test_popup_round_converts_to_modal_with_plain_module_classes(tmp_path):
    mp, data = _popup_design(tmp_path)
    for unit, comp in (("ev__hist", "ModalHistory"), ("ev__list", "ModalList")):
        manifest = json.loads((tmp_path / unit / "manifest.json").read_text())
        html, css, _ = popup.draft(manifest, data["units"][unit], data["theme"], mp, unit, {})
        assert 'class="popup-body"' in html and "modal-large" in html and popup.SKELETON in html
        assert "<p " not in html and "<span " not in html                     # out of reach of base p/span rules
        tsx, scss_text = react.convert_modal(html, css, comp, unit)
        assert "import Modal from './Modal'" in tsx and f"import style from './{comp}.module.scss'" in tsx
        assert 'wrapperClassName="modal-large"' in tsx and "haveScroll" in tsx and "hideCancelButton" in tsx
        assert "handleClickConfirm={close}" in tsx and "hideConfirmButton" not in tsx and "hideCloseButton" not in tsx
        assert ":global" not in scss_text and "ReactModal" not in scss_text and "modal-title" not in scss_text
        assert scss_text.count(".popup-body {") == 1
    assert "title=" not in tsx and "Danh sách" in tsx                  # ev__list: title is content, no title prop
    assert "\n.item {" in scss_text


def test_popup_round_converts_to_alert_helper(tmp_path):
    mp, data = _popup_design(tmp_path)
    manifest = json.loads((tmp_path / "ev__ok" / "manifest.json").read_text())
    html, css, _ = popup.draft(manifest, data["units"]["ev__ok"], data["theme"], mp, "ev__ok", {})
    ts, scss_text = react.convert_alert(html, css, "AlertOk", "ev__ok", "success", trigger="claim")
    assert ts.startswith("import style from './AlertOk.module.scss'")
    assert "showSuccess('', { title: \"Chúc mừng\", customHtml: alertOkHtml(), confirmBtn: \"OK\" })" in ts
    assert "opened by: claim" in ts and "export const alertOkHtml = () =>" in ts
    assert "class=\"${style['popup-body']}\"" in ts and "${style['card']}" in ts and "Tên" in ts
    assert "canClose" not in ts and "customClass" not in ts
    assert ":global" not in scss_text and "swal2" not in scss_text and "\n.card {" in scss_text
    assert "url(/images/card.png)" in scss_text


def test_identical_and_near_identical_cuts_become_one_file(tmp_path):
    import numpy as np
    from PIL import Image
    from psd2ui import plan
    a = np.zeros((20, 30, 4), np.uint8)
    a[..., 3] = 255
    a[5:10, 5:20, 0] = 200
    near = a.copy()
    near[6, 6, 0] = 203                                         # render rounding: still the same art
    other = a.copy()
    other[5:10, 5:20, 1] = 90                                  # different art, same size
    d = plan.Duplicates()
    (tmp_path / "assets").mkdir()
    for name, arr in (("x_flag_10", a), ("x_flag", a), ("x_flag_3", near), ("x_flag_4", other)):
        Image.fromarray(arr).save(tmp_path / "assets" / f"{name}.png")
        d.add(f"assets/{name}.png", Image.fromarray(arr))
    remap = d.merge(tmp_path, log=lambda *_: None)
    assert remap == {"assets/x_flag_10.png": "assets/x_flag.png", "assets/x_flag_3.png": "assets/x_flag.png"}
    assert sorted(f.name for f in (tmp_path / "assets").iterdir()) == ["x_flag.png", "x_flag_4.png"]
    (tmp_path / "assets" / "s_2.svg").write_text("<svg/>")
    (tmp_path / "assets" / "s.svg").write_text("<svg/>")
    assert plan.dedup_svgs(tmp_path) == {"assets/s_2.svg": "assets/s.svg"}


def test_merged_file_names_are_rewritten_as_whole_names_only(tmp_path):
    from psd2ui import plan
    f = tmp_path / "a.scss"
    f.write_text("a { background: url(/images/wc_bg_6.png); } b { background: url(/images/wc_bg_6.png.bak); }\n"
                 "c { background: url(/images/xwc_bg_6.png); } d { background: url('assets/wc_bg_6.png'); }")
    assert plan.rewrite_file_refs([f], {"wc_bg_6.png": "wc_bg_4.png"}) == 1
    t = f.read_text()
    assert t.count("wc_bg_4.png") == 3 and "xwc_bg_6.png" in t   # a longer name containing it is left alone


def test_prune_deletes_only_unused_installed_images_and_a_recut_keeps_them_out(tmp_path):
    from psd2ui import cli, prune
    out, proj = tmp_path / "design", tmp_path / "app"
    (out / "assets").mkdir(parents=True)
    img = proj / "public" / "images"
    img.mkdir(parents=True)
    (proj / "src").mkdir()
    (proj / "package.json").write_text('{"scripts": {}}')
    for n in ("a.png", "b.png", "item_1.png", "item_2.png", "c.png", "state__on.png", "gone.png"):
        (out / "assets" / n).write_bytes(n.encode())
    (img / "own.png").write_bytes(b"project's own, unreferenced")
    cli.install_assets(out, img, proj, force=False)
    (proj / "src" / "a.tsx").write_text(
        "const x = `/images/item_${id}.png`; const y = '/images/a.png'; import b from './Base.module.scss'; "
        "<i className={b.state} />")
    (proj / "src" / "s.scss").write_text(".c { background: url(/images/ca.png); } .q { background: url(/images/xc.png.bak) }")
    unused, _ = prune.find_unused(proj, prune.candidates(proj, out, None))
    # dynamic item_${id} keeps item_*, `.state` keeps state__on, b / c / gone are unused, own.png is not a candidate
    assert unused == ["b.png", "c.png", "gone.png"]
    (proj / "src" / "Base.module.scss").write_text(".gone { background: url(/images/gone.png); }")  # never counts as use
    assert "gone.png" in prune.find_unused(proj, ["gone.png"])[0]

    class A:  # cmd_prune --apply
        project, out_, prefix, apply = str(proj), str(out), None, True
    a = A()
    a.out = a.out_
    cli.cmd_prune(a)
    assert not (img / "b.png").exists() and (img / "a.png").exists() and (img / "own.png").exists()
    cli.install_assets(out, img, proj, force=False)        # a re-cut does not bring the pruned files back
    assert not (img / "b.png").exists() and not (img / "gone.png").exists()
    cli.install_assets(out, img, proj, force=True)         # --force does
    assert (img / "b.png").exists()
