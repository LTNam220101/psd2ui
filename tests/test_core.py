"""Regression tests for the pure logic of psd2ui (no Photoshop, no browser, no PSD files)."""

import json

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


def test_modal_conversion_uses_project_modal_and_drops_own_classes():
    html = ('<div class="stage"><div class="ReactModal__Overlay"><div class="ReactModal__Content swing-in-top-fwd modal-rules">'
            '<div class="modal-description"><div class="modal-title">Thể lệ</div></div>'
            '<div class="modal-content"><p class="modal-rules__text">Hi</p></div><a class="close"></a>'
            '</div></div></div>')
    tsx, block = react.convert_modal(html, ".stage{width:1px} .modal-rules .x{margin:4px}", "ModalRules", "u1")
    assert 'wrapperClassName="modal-rules"' in tsx          # <Modal> adds the other classes itself
    assert 'title="Thể lệ"' in tsx and "hideConfirmButton" in tsx and "hideCloseButton" not in tsx
    assert 'className="modal-rules__text"' in tsx           # global class, not a CSS-module lookup
    assert ".stage" not in block and "px2res(margin, 4)" in block  # preview-only rules dropped
    assert block.startswith("// psd2ui:u1 begin") and block.rstrip().endswith("// psd2ui:u1 end")


def test_alert_conversion_builds_show_call():
    html = ('<div class="stage"><div class="swal2-popup popup-alert popup-success popup-claim"><button class="swal2-close"></button>'
            '<h2 class="swal2-title"><span>Chúc mừng</span></h2><div class="swal2-html-container">'
            '<div class="popup-alert__message">Quà<br>sinh nhật</div><div class="popup-alert__items">'
            '<div class="popup-alert__item"><div class="popup-alert__item--icon"><img src="assets/a.png"></div>'
            '<div class="popup-alert__item--name">Vé</div></div></div></div>'
            '<div class="swal2-actions"><button class="swal2-confirm">Nhận</button></div></div></div>')
    call, _ = react.convert_alert(html, ".a{}", "u2", "success")
    assert "showSuccess(" in call and '"Quà<br>sinh nhật"' in call
    assert '"image": "/images/a.png"' in call and '"confirmBtn": "Nhận"' in call
    assert '"customClass": "popup-success popup-claim"' in call   # showSuccess default class is replaced, so repeated
    assert "canClose" not in call                                  # close button present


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


def test_install_block_is_idempotent(tmp_path):
    f = tmp_path / "_modal.scss"
    f.write_text(".keep { color: red; }\n")
    one = "// psd2ui:u begin\n.a{}\n// psd2ui:u end\n"
    assert popup.install_block(f, one, "u") == "added"
    assert popup.install_block(f, one.replace(".a{}", ".b{}"), "u") == "updated"
    text = f.read_text()
    assert text.count("psd2ui:u begin") == 1 and ".b{}" in text and ".a{}" not in text and ".keep" in text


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
    bad = {"units": {"u1": {"component": "Rules", "role": "modal"}, "nope": {}},
           "elements": {"u1": {"zzz": {}}},
           "animations": {"u1": {"img": {"preset": "wobble"}, "t1": {"preset": "float", "trigger": "hover"}}},
           "split": ["x"]}
    probs = " | ".join(mapping.validate(tmp_path, bad))
    for expected in ("unknown unit 'nope'", "unknown element id 'zzz'", "unknown preset 'wobble'",
                     "is a idle preset, trigger says hover", "start with Modal", "split entry"):
        assert expected in probs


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


def test_draft_turns_evenly_spaced_siblings_into_flex_and_keeps_exact_boxes():
    from psd2ui import draft
    row = {"type": "group", "id": "g1", "name": "Tabs", "box": [10, 20, 340, 50],
           "children": [_img(1, 130, 20), _img(2, 10, 20), _img(3, 250, 20)]}   # out of order, 20 px gaps
    lone = _img(4, 600, 500, 80, 80)
    manifest = {"size": [1920, 1080], "tree": [row, lone]}
    html, css, _ = draft.build(manifest, {}, {}, "u")
    assert "display: flex; flex-direction: row; gap: 20px;" in css
    assert html.index('class="i2"') < html.index('class="i1"') < html.index('class="i3"')  # DOM in visual order
    assert ".i4 { position: absolute; left: 600px; top: 500px; width: 80px; height: 80px;" in css


def test_draft_applies_mapping_fields_lists_and_motion():
    from psd2ui import draft
    items = [_img(i, 10 + 120 * i, 0) for i in range(3)]
    manifest = {"size": [1920, 1080], "tree": [{"type": "group", "id": "g9", "name": "Rewards",
                                                  "box": [10, 0, 340, 50], "children": items}]}
    mp = {"lists": {"u": [{"field": "rewards", "elements": ["i0", "i1", "i2"]}]},
          "animations": {"u": {"g9": {"preset": "float", "trigger": "idle", "delay": 0.3}}}}
    html, css, _ = draft.build(manifest, {}, mp, "u")
    assert 'data-list="rewards"' in html and 'data-anim="float"' in html
    assert "@keyframes float" in css and "animation-delay: 0.3s" in css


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
