import json
import shutil
import subprocess
from pathlib import Path

import pytest
from app.native_content_v1 import NativeContentStore, validate_native_snapshot

def snapshot(revision=1):
    return {"version": 1, "revision": revision,
            "root": {"tag": "div", "style": {"display": "grid",
                       "gridTemplateColumns": "1fr 1fr 1fr", "gap": "8px"},
                     "children": [{"tag": "img", "media_index": 0},
                                  {"tag": "img", "media_index": 1},
                                  {"tag": "p", "text": "example"}]}}


def test_native_grid_accepts_six_decimal_computed_track_and_image_widths():
    payload = snapshot()
    columns = "250.65625px 250.671875px 250.671875px"
    payload["root"]["style"]["gridTemplateColumns"] = columns
    payload["root"]["children"][0]["style"] = {"width": "250.671875px"}
    validated = validate_native_snapshot(payload)
    assert validated["root"]["style"]["gridTemplateColumns"] == columns
    assert validated["root"]["children"][0]["style"]["width"] == "250.671875px"


def test_native_image_layout_styles_are_bounded_and_round_trip():
    payload = snapshot()
    styles = {
        "objectFit": "cover",
        "objectPosition": "50% 50%",
        "maxWidth": "250.65625px",
        "marginLeft": "auto",
        "marginRight": "auto",
        "aspectRatio": "250.65625 / 201",
        "gridAutoFlow": "row dense",
        "gridRowStart": "1",
        "gridColumnStart": "2",
        "alignContent": "center",
        "justifyItems": "stretch",
        "flexGrow": "1",
        "flexShrink": "1",
        "flexBasis": "0px",
        "order": "2",
    }
    payload["root"]["style"].update(styles)
    validated = validate_native_snapshot(payload)
    for key, value in styles.items():
        assert validated["root"]["style"][key] == value

    for key, value in (("objectPosition", "left;display:block"),
                       ("aspectRatio", "calc(1 / 1)"),
                       ("gridColumnStart", "span 999999")):
        invalid = snapshot()
        invalid["root"]["style"][key] = value
        with pytest.raises(ValueError, match="Unsupported CSS property"):
            validate_native_snapshot(invalid)


def test_native_positioned_card_styles_are_bounded_and_round_trip():
    payload = snapshot()
    styles = {
        "position": "relative",
        "top": "-2px",
        "right": "0px",
        "bottom": "12.5px",
        "left": "10px",
    }
    payload["root"]["style"].update(styles)
    validated = validate_native_snapshot(payload)
    for key, value in styles.items():
        assert validated["root"]["style"][key] == value

    for key, value in (("position", "fixed"), ("top", "calc(100% - 1px)"),
                       ("left", "-12345px")):
        invalid = snapshot()
        invalid["root"]["style"][key] = value
        with pytest.raises(ValueError, match="Unsupported CSS property"):
            validate_native_snapshot(invalid)


def test_native_typography_provenance_is_bounded_and_round_trips():
    payload = snapshot()
    styles = {
        "fontSize": "14px",
        "lineHeight": "21px",
        "letterSpacing": "0.2px",
        "fontWeight": "600",
        "typographySource": "authored",
    }
    payload["root"]["style"].update(styles)
    validated = validate_native_snapshot(payload)
    for key, value in styles.items():
        assert validated["root"]["style"][key] == value


def test_native_snapshot_accepts_valid_css_color4_foreground_surface_and_border():
    payload = snapshot()
    colors = {
        "color": "oklab(0.683029 -0.16619 0.102668 / 0.15)",
        "backgroundColor": "oklab(0.159065 0.00000723451 0.00000317395 / 0.08)",
        "borderColor": "color(srgb 0.952941 0.952941 0.952941 / 0.82)",
        "colorSource": "authored",
    }
    payload["root"]["style"].update(colors)
    validated = validate_native_snapshot(payload)
    for key, value in colors.items():
        assert validated["root"]["style"][key] == value


def test_native_content_worker_interaction_vm():
    node = shutil.which("node")
    if node is None:
        return
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [node, "tests/native_content_v1.mjs"],
        cwd=root, check=False, capture_output=True, text=True, timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "native-content-request-scoped-interaction-actions-passed" in result.stdout


def test_native_interaction_ids_are_unique_typed_and_private_to_web_chat():
    from app.native_content_v1 import native_public_v1_tree

    payload = {
        "version": 1, "revision": 8,
        "root": {"tag": "div", "children": [
            {"tag": "input", "interaction_id": "nc_8_1",
             "control": {"kind": "checkbox", "label": "Enable", "disabled": False, "checked": False}},
            {"tag": "details", "interaction_id": "nc_8_2",
             "control": {"kind": "disclosure", "open": False},
             "children": [{"tag": "summary", "text": "More"}]},
            {"tag": "select", "interaction_id": "nc_8_3",
             "control": {"kind": "select", "label": "Mode", "disabled": False, "selected": "a"},
             "children": [
                 {"tag": "option", "text": "A", "control": {"kind": "option", "value": "a", "disabled": False, "selected": True}},
                 {"tag": "option", "text": "B", "control": {"kind": "option", "value": "b", "disabled": False, "selected": False}},
             ]},
        ]},
    }
    validated = validate_native_snapshot(payload)
    assert validated["root"]["children"][0]["interaction_id"] == "nc_8_1"
    assert validated["root"]["children"][1]["interaction_id"] == "nc_8_2"
    assert validated["root"]["children"][2]["interaction_id"] == "nc_8_3"
    legacy = native_public_v1_tree(validated["root"])
    assert "interaction_id" not in json.dumps(legacy)

    duplicate = json.loads(json.dumps(payload))
    duplicate["root"]["children"][1]["interaction_id"] = "nc_8_1"
    with pytest.raises(ValueError):
        validate_native_snapshot(duplicate)

    unsafe = json.loads(json.dumps(payload))
    unsafe["root"]["children"][0]["interaction_id"] = "nc_8_1;alert(1)"
    with pytest.raises(ValueError):
        validate_native_snapshot(unsafe)

    wrong_tag = json.loads(json.dumps(payload))
    wrong_tag["root"]["children"][0]["tag"] = "div"
    with pytest.raises(ValueError):
        validate_native_snapshot(wrong_tag)



def test_native_multi_select_listbox_is_typed_and_backward_compatible():
    from app.native_content_v1 import native_public_v1_tree

    payload={
        "version":1,"revision":12,
        "root":{"tag":"div","children":[
            {"tag":"div","control":{"kind":"listbox","label":"Filters","disabled":False,
                "group":"lb_12","multiselectable":True},"children":[
                {"tag":"button","interaction_id":"nc_12_1","control":{
                    "kind":"listbox_option","label":"Open","disabled":False,"selected":True,
                    "group":"lb_12","multiselectable":True}},
                {"tag":"button","interaction_id":"nc_12_2","control":{
                    "kind":"listbox_option","label":"Assigned","disabled":False,"selected":True,
                    "group":"lb_12","multiselectable":True}},
                {"tag":"button","interaction_id":"nc_12_3","control":{
                    "kind":"listbox_option","label":"Closed","disabled":False,"selected":False,
                    "group":"lb_12","multiselectable":True}},
            ]},
        ]},
    }
    validated=validate_native_snapshot(payload)
    listbox=validated["root"]["children"][0]
    assert listbox["control"]["multiselectable"] is True
    assert [item["control"]["selected"] for item in listbox["children"]]==[True,True,False]
    assert "interaction_id" not in json.dumps(native_public_v1_tree(validated["root"]))

    legacy={
        "version":1,"revision":13,
        "root":{"tag":"div","children":[
            {"tag":"div","control":{"kind":"listbox","label":"Legacy","disabled":False,"group":"lb_13"},
             "children":[
                {"tag":"button","interaction_id":"nc_13_1","control":{
                    "kind":"listbox_option","label":"A","disabled":False,"selected":True,"group":"lb_13"}},
                {"tag":"button","interaction_id":"nc_13_2","control":{
                    "kind":"listbox_option","label":"B","disabled":False,"selected":False,"group":"lb_13"}},
             ]},
        ]},
    }
    assert validate_native_snapshot(legacy)["root"]["children"][0]["control"]["multiselectable"] is False

    single_invalid=json.loads(json.dumps(legacy))
    single_invalid["root"]["children"][0]["children"][1]["control"]["selected"]=True
    with pytest.raises(ValueError,match="multiple selected"):
        validate_native_snapshot(single_invalid)

    mismatched=json.loads(json.dumps(payload))
    mismatched["root"]["children"][0]["children"][0]["control"]["multiselectable"]=False
    with pytest.raises(ValueError,match="mode"):
        validate_native_snapshot(mismatched)


def test_native_semantic_tabs_are_typed_and_private_to_web_chat():
    from app.native_content_v1 import native_public_v1_tree

    payload = {
        "version": 1, "revision": 9,
        "root": {"tag": "div", "children": [
            {"tag": "div", "control": {"kind": "tablist", "group": "tg_1"},
             "children": [
                 {"tag": "button", "interaction_id": "nc_9_1",
                  "control": {"kind": "tab", "label": "Overview", "disabled": False,
                              "selected": True, "group": "tg_1"}},
                 {"tag": "button", "interaction_id": "nc_9_2",
                  "control": {"kind": "tab", "label": "Details", "disabled": False,
                              "selected": False, "group": "tg_1"}},
             ]},
        ]},
    }
    validated = validate_native_snapshot(payload)
    tabs = validated["root"]["children"][0]
    assert tabs["control"] == {"kind": "tablist", "group": "tg_1"}
    assert [node["control"]["selected"] for node in tabs["children"]] == [True, False]
    public = native_public_v1_tree(validated["root"])
    assert "interaction_id" not in json.dumps(public)
    assert "tablist" not in json.dumps(public)

    invalid = json.loads(json.dumps(payload))
    invalid["root"]["children"][0]["children"][1]["control"]["group"] = "tg_0"
    with pytest.raises(ValueError):
        validate_native_snapshot(invalid)

    no_selected_tab = json.loads(json.dumps(payload))
    for tab in no_selected_tab["root"]["children"][0]["children"]:
        tab["control"]["selected"] = False
    with pytest.raises(ValueError, match="exactly one selected tab"):
        validate_native_snapshot(no_selected_tab)


    invalid = json.loads(json.dumps(payload))
    invalid["root"]["children"][1:] = [{"tag": "button", "interaction_id": "nc_9_3",
        "control": {"kind": "tab", "label": "Other", "disabled": False,
                    "selected": False, "group": "tg_2"}}]
    with pytest.raises(ValueError):
        validate_native_snapshot(invalid)


def test_native_semantic_toggles_are_typed_and_private_to_web_chat():
    from app.native_content_v1 import native_public_v1_tree

    payload = {
        "version": 1, "revision": 10,
        "root": {"tag": "div", "children": [
            {"tag": "button", "interaction_id": "nc_10_1",
             "control": {"kind": "toggle", "label": "Revenue series",
                         "disabled": False, "pressed": False}},
        ]},
    }
    validated = validate_native_snapshot(payload)
    control = validated["root"]["children"][0]["control"]
    assert control["kind"] == "toggle"
    assert control["pressed"] is False
    public = native_public_v1_tree(validated["root"])
    assert "interaction_id" not in json.dumps(public)
    assert "toggle" not in json.dumps(public)

    invalid = json.loads(json.dumps(payload))
    invalid["root"]["children"][0]["control"]["pressed"] = "false"
    with pytest.raises(ValueError):
        validate_native_snapshot(invalid)

    invalid = json.loads(json.dumps(payload))
    invalid["root"]["children"][0]["control"]["kind"] = "run"
    with pytest.raises(ValueError):
        validate_native_snapshot(invalid)


def test_native_sidecar_is_versioned_and_owner_isolated(tmp_path):
    store = NativeContentStore(tmp_path)
    assert store.publish("req_12345678", "key_a", snapshot())
    assert not store.publish("req_12345678", "key_b", snapshot(2))
    assert store.publish("req_12345678", "key_a", snapshot()), "byte-identical replay must ACK idempotently"
    assert store.publish("req_12345678", "key_a", snapshot(2))
    assert store.get("req_12345678", "key_b") is None
    assert store.persist("req_12345678", "key_a")
    assert NativeContentStore(tmp_path).get("req_12345678", "key_a")["revision"] == 2
    assert NativeContentStore(tmp_path).get("req_12345678", "key_b") is None

@pytest.mark.parametrize("payload", [
    {"version": 1, "revision": 1, "root": {"tag": "script", "text": "alert(1)"}},
    {"version": 1, "revision": 1, "root": {"tag": "img", "media_index": 0, "src": "https://evil"}},
    {"version": 1, "revision": 1, "root": {"tag": "div", "style": {"backgroundImage": "url(x)"}}},
    {"version": 1, "revision": 1, "root": {"tag": "div", "style": {"color": "red;position:fixed"}}},
    {"version": 1, "revision": 1, "root": {"tag": "div", "children": [{"tag": "iframe"}]}},
    {"version": 1, "revision": 1, "root": {"tag": "div", "children": []}, "html": "<div>"},
    {"version": 1, "revision": 0, "root": {"tag": "p"}},
])
def test_disallowed_native_content_is_rejected(payload):
    with pytest.raises(ValueError):
        validate_native_snapshot(payload)

def test_empty_and_merged_table_cells_roundtrip_without_shifting_columns(tmp_path):
    from app.native_content_v1 import native_public_v1_tree

    doc = {"version": 1, "revision": 1, "root": {
        "tag": "table", "children": [
            {"tag": "thead", "children": [{"tag": "tr", "children": [
                {"tag": "th", "col_span": 3, "row_span": 2, "text": "合并表头"},
                {"tag": "th"},
            ]}]},
            {"tag": "tbody", "children": [{"tag": "tr", "children": [
                {"tag": "td"},
                {"tag": "td", "text": "保留原列"},
            ]}]},
        ]}}
    value = validate_native_snapshot(doc)
    header = value["root"]["children"][0]["children"][0]["children"]
    body = value["root"]["children"][1]["children"][0]["children"]
    assert len(header) == len(body) == 2
    assert header[0]["col_span"] == 3 and header[0]["row_span"] == 2
    assert header[1] == {"tag": "th"}
    assert body[0] == {"tag": "td"}
    assert body[1]["text"] == "保留原列"
    store = NativeContentStore(tmp_path)
    assert store.publish("req_tablemerge12345", "owner", doc)
    assert store.persist("req_tablemerge12345", "owner")
    assert NativeContentStore(tmp_path).get("req_tablemerge12345", "owner") == value
    public = native_public_v1_tree(value["root"])
    assert "col_span" not in public["children"][0]["children"][0]["children"][0]
    assert "row_span" not in public["children"][0]["children"][0]["children"][0]


@pytest.mark.parametrize("tag,spans", [
    ("div", {"col_span": 2}),
    ("tr", {"row_span": 2}),
    ("td", {"col_span": 0}),
    ("th", {"col_span": True}),
    ("th", {"col_span": 257}),
    ("td", {"row_span": -1}),
    ("td", {"row_span": 1}),
    ("td", {"row_span": 257}),
    ("td", {"row_span": "2"}),
])
def test_table_spans_reject_non_cells_and_untrusted_bounds(tag, spans):
    with pytest.raises(ValueError):
        validate_native_snapshot({"version": 1, "revision": 1,
                                  "root": {"tag": tag, **spans}})


def test_bounded_table_box_model_preserves_private_layout_not_legacy_v1():
    from app.native_content_v1 import native_public_v1_tree

    doc = {"version": 1, "revision": 1, "root": {
        "tag": "table",
        "style": {"boxSizing": "border-box", "borderCollapse": "collapse",
                  "borderSpacing": "0px 2.5px"},
        "children": [{"tag": "tr", "children": [{"tag": "td"}]}]}}
    safe = validate_native_snapshot(doc)["root"]
    assert safe["style"] == doc["root"]["style"]
    legacy = native_public_v1_tree(safe)
    assert legacy["style"] == {}
    assert legacy["children"][0]["children"][0] == {"tag": "td"}


@pytest.mark.parametrize("tag,style", [
    ("table", {"borderSpacing": "0px 0px;url(https://evil.invalid)"}),
    ("table", {"borderSpacing": "calc(10px)"}),
    ("table", {"borderSpacing": "1px 2px 3px"}),
    ("td", {"borderSpacing": "0px 0px"}),
    ("table", {"boxSizing": "border-box;position:fixed"}),
    ("table", {"borderCollapse": "collapse;display:none"}),
])
def test_table_box_model_refuses_unsafe_style_values(tag, style):
    with pytest.raises(ValueError):
        validate_native_snapshot({"version": 1, "revision": 1, "root": {
            "tag": tag, "style": style}})


@pytest.mark.parametrize("color", [
    "oklab(0.683029 -0.16619 0.102668 / 0.15)",
    "oklab(0.159065 0.00000723451 0.00000317395 / 0.08)",
    "color(srgb 0.952941 0.952941 0.952941 / 0.82)",
])
def test_observed_windows_linux_modern_colors_survive_native_contract(color):
    card = {"version": 1, "revision": 1, "root": {
        "tag": "div", "style": {"color": color, "backgroundColor": color,
                                "borderColor": color},
        "children": [{"tag": "p", "text": "安全颜色"}]}}
    assert validate_native_snapshot(card)["root"]["style"]["backgroundColor"] == color
    vector = {"version": 1, "revision": 1, "root": {
        "tag": "svg", "attrs": {"viewBox": "0 0 650 300"},
        "children": [{"tag": "path", "attrs": {
            "d": "M0 0 L20 50", "stroke": color}}]}}
    assert validate_native_snapshot(vector)["root"]["children"][0]["attrs"]["stroke"] == color


@pytest.mark.parametrize("unsafe", [
    "color(srgb 0 0 0);background:url(https://evil.invalid)",
    "oklab(var(--secret) 0 0)",
    "color(srgb 0 0 0 / url(#x))",
    "color(display-p3 1 1 1)",
    "oklab(1 0 0) url(https://evil.invalid)",
    "oklab(1 0 0 / 0.5)!important",
])
def test_modern_css_colors_are_numeric_and_reject_nested_or_active_values(unsafe):
    with pytest.raises(ValueError):
        validate_native_snapshot({"version": 1, "revision": 1,
            "root": {"tag": "div", "style": {"backgroundColor": unsafe}}})
    with pytest.raises(ValueError):
        validate_native_snapshot({"version": 1, "revision": 1,
            "root": {"tag": "svg", "attrs": {"fill": unsafe}}})


@pytest.mark.parametrize("padding,width", [
    ("8px 8px 8px 0px", "159.219px"),
    ("8px 0px 8px 8px", "385.609px"),
    ("8px", "229.531px"),
    ("0", "36.5px"),
])
def test_windows_linux_table_cell_padding_and_fractional_width_contract(padding, width):
    value = validate_native_snapshot({"version": 1, "revision": 1,
        "root": {"tag": "th", "style": {"padding": padding, "width": width},
                 "text": "表格完整保真"}})
    assert value["root"]["style"]["padding"] == padding
    assert value["root"]["style"]["width"] == width


@pytest.mark.parametrize("unsafe", [
    "8px 8px 8px 0px;position:absolute",
    "8px 8px 8px 0px 1px",
    "8px calc(10px)",
    "8px url(https://evil.invalid)",
    "-1px 0px",
    "8px 8px !important",
])
def test_table_padding_stays_strictly_length_only(unsafe):
    with pytest.raises(ValueError):
        validate_native_snapshot({"version": 1, "revision": 1,
            "root": {"tag": "td", "style": {"padding": unsafe}, "text": "安全"}})


def test_request_scoped_mathml_preserves_units_operators_and_scripts(tmp_path):
    from app.native_content_v1 import native_public_v1_tree
    formula = {"tag": "math", "style": {"display": "block math"},
        "children": [{"tag": "mrow", "children": [
            {"tag": "msub", "children": [
                {"tag": "mi", "text": "N"}, {"tag": "mtext", "text": "每炉"}]},
            {"tag": "mo", "text": "="},
            {"tag": "mover", "children": [
                {"tag": "mo", "text": "∑"}, {"tag": "mi", "text": "n"}]},
            {"tag": "mtext", "text": "万元"}]}]}
    katex_mathml = {"tag": "math", "children": [{
        "tag": "semantics", "children": [
            {"tag": "mrow", "children": [
                {"tag": "mfrac", "children": [
                    {"tag": "mi", "text": "x"}, {"tag": "mi", "text": "y"},
                ]},
            ]},
            {"tag": "annotation", "text": r"\frac{x}{y}"},
        ],
    }]}
    value = {"version": 1, "revision": 1,
        "root": {"tag": "div", "children": [formula, katex_mathml]}}
    assert validate_native_snapshot(value) == value
    store = NativeContentStore(tmp_path)
    assert store.publish("req_mathtestv26701", "owner", value)
    assert store.persist("req_mathtestv26701", "owner")
    assert NativeContentStore(tmp_path).get("req_mathtestv26701", "owner") == value
    # Old clients receive inert HTML-only span nodes, not unrecognized MathML.
    public = native_public_v1_tree(formula)
    assert public["tag"] == "span"
    assert public["children"][0]["children"][0]["tag"] == "span"
    assert "display" not in public.get("style", {})


@pytest.mark.parametrize("bad", [
    {"tag": "math", "children": [{"tag": "div", "text": "spoof"}]},
    {"tag": "mfrac", "children": [{"tag": "img", "media_index": 0}]},
    {"tag": "mtext", "style": {"backgroundImage": "url(x)"}},
    {"tag": "mtext", "onclick": "alert(1)"},
    {"tag": "math", "children": [{"tag": "script", "text": "bad"}]},
])
def test_request_scoped_mathml_fails_closed_on_unsafe_nodes(bad):
    with pytest.raises(ValueError):
        validate_native_snapshot({"version": 1, "revision": 1, "root": bad})


def test_sanitized_svg_chart_roundtrip_with_internal_clip(tmp_path):
    """True chart geometry/axis labels stay in the private validated SVG tree."""
    from app.native_content_v1 import native_public_v1_tree
    path = {"tag": "path", "attrs": {"d": "M0 220 L100 210 L200 185 L500 20",
                                    "fill": "none", "stroke": "#2288cc"}}
    chart = {"tag": "svg", "attrs": {"viewBox": "0 0 650 300",
                                    "width": "650", "height": "300"},
             "children": [
                 {"tag": "defs", "children": [
                     {"tag": "clippath", "attrs": {"id": "recharts-clip"},
                      "children": [{"tag": "rect", "attrs": {
                          "x": "0", "y": "0", "width": "600", "height": "280"}}]}]},
                 {"tag": "g", "attrs": {"clip-path": "url(#recharts-clip)"},
                  "children": [path]},
                 {"tag": "text", "text": "75万元",
                  "attrs": {"x": "24", "y": "38", "fill": "#333333",
                            "text-anchor": "end"}}]}
    data = {"version": 1, "revision": 1, "root": {"tag": "div", "children": [chart]}}
    assert validate_native_snapshot(data) == data
    store = NativeContentStore(tmp_path)
    assert store.publish("req_sanitizedsvg12345", "owner", data)
    assert store.persist("req_sanitizedsvg12345", "owner")
    assert NativeContentStore(tmp_path).get("req_sanitizedsvg12345", "owner") == data
    public = native_public_v1_tree(chart)
    assert public["tag"] == "span"
    assert "attrs" not in public
    assert public["children"][2]["text"] == "75万元"
    assert "attrs" not in public["children"][1]["children"][0]


@pytest.mark.parametrize("invalid", [
    {"tag": "svg", "attrs": {"href": "https://evil.example"}},
    {"tag": "svg", "attrs": {"onclick": "alert(1)"}},
    {"tag": "svg", "attrs": {"fill": "url(#external)"}},
    {"tag": "svg", "attrs": {"viewBox": "0 0 1 1;position:fixed"}},
    {"tag": "svg", "children": [{"tag": "foreignobject", "text": "script"}]},
    {"tag": "svg", "children": [{"tag": "script", "text": "alert(1)"}]},
    {"tag": "path", "attrs": {"d": "M0 0"}},
    {"tag": "svg", "children": [{"tag": "div", "text": "HTML inside SVG"}]},
    {"tag": "svg", "children": [{"tag": "path", "attrs": {
        "d": "M0 0 L10 10", "stroke": "url(https://evil.example)"}}]},
    {"tag": "svg", "children": [{"tag": "path", "attrs": {
        "d": "M0 0 L10 10", "clip-path": "url(https://evil.example)"}}]},
    {"tag": "svg", "children": [{"tag": "path", "attrs": {"d": "M0 0 L10 10",
        "onload": "alert(1)"}}]},
    {"tag": "svg", "children": [{"tag": "image", "attrs": {"href": "data:..."}}]},
    {"tag": "svg", "children": [{"tag": "circle", "text": "bad"}]},
])
def test_svg_rejects_active_or_nonlocal_markup(invalid):
    with pytest.raises(ValueError):
        validate_native_snapshot({"version": 1, "revision": 1, "root": invalid})


def test_image_free_native_reply_does_not_claim_extra_archive_identity():
    from app.native_content_v1 import native_layout_summary, native_image_identity_candidates
    value = validate_native_snapshot({"version": 1, "revision": 1,
        "root": {"tag": "div", "children": [{"tag": "table", "children": [
            {"tag": "tbody", "children": [{"tag": "tr", "children": [
                {"tag": "td", "text": "安全表格"}]}]}]}]}})
    facts = native_layout_summary(value, 1)
    assert facts["images"] == 0
    assert facts["archived_assets"] == 1
    assert facts["media_mapping_complete"] is False
    assert native_image_identity_candidates(value, [{"sha256": "a" * 64}])["status"] == "unavailable"


def test_safe_layout_is_preserved():
    assert validate_native_snapshot(snapshot()) == snapshot()

def test_large_safe_native_tree_is_preserved_without_silent_truncation():
    # This many blocks exceeded the earlier 420-node cutoff, causing MV3C
    # to quietly revert to Markdown even though the original answer was ready.
    rich = {"version": 1, "revision": 7, "root": {
        "tag": "div", "children": [
            {"tag": "div", "children": [{"tag": "p", "text": f"block {g}-{i}"}
                for i in range(60)]}
            for g in range(12)
        ],
    }}
    assert validate_native_snapshot(rich) == rich
    # Keep a hard, deterministic limit; never publish a truncated tree.
    rich["root"]["children"].extend([
        {"tag": "div", "children": [
            {"tag": "div", "children": [{"tag": "p", "text": f"extra {g}-{part}-{i}"}
                for i in range(140)]} for part in range(2)]} for g in range(110)
    ])
    with pytest.raises(ValueError, match="exceeds limit|too large"):
        validate_native_snapshot(rich)


def test_private_snapshot_permissions(tmp_path):
    import os
    store = NativeContentStore(tmp_path)
    rid = "req_private12345678"
    assert store.publish(rid, "private_key", snapshot())
    assert store.persist(rid, "private_key")
    assert os.stat(store.root).st_mode & 0o777 == 0o700
    assert os.stat(store.root / (rid + ".json")).st_mode & 0o777 == 0o600

def test_native_worker_observer_node_regression():
    import subprocess
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    subprocess.run(["node", "--test", "tests/native_content_v1.mjs"],
                   cwd=root, check=True, timeout=20)

def test_expired_disk_and_live_snapshots_are_unreadable(tmp_path, monkeypatch):
    import os
    import time
    from app import native_content_v1 as native
    store = NativeContentStore(tmp_path)
    rid = "imgreq_expired1234567"
    assert store.publish(rid, "key_a", snapshot())
    assert store.persist(rid, "key_a")
    old_time = time.time() - 91 * 86400
    path = store.root / (rid + ".json")
    os.utime(path, (old_time, old_time))
    # A freshly restarted store must refuse the expired persisted snapshot.
    assert NativeContentStore(tmp_path).get(rid, "key_a") is None
    assert not path.exists()
    # Long-running workers must also expire in-memory snapshots after 90 days.
    future_time = time.time() + 91 * 86400
    monkeypatch.setattr(native.time, "time", lambda: future_time)
    assert store.get(rid, "key_a") is None


def test_periodic_cleanup_covers_images_responses_and_chat_requests(tmp_path):
    import os
    import time
    store = NativeContentStore(tmp_path)
    stale = ["imgreq_oldimage12345", "resp_oldreply12345", "req_oldchat12345"]
    for rid in stale:
        assert store.publish(rid, "key_a", snapshot())
        assert store.persist(rid, "key_a")
        path = store.root / (rid + ".json")
        age = time.time() - 91 * 86400
        os.utime(path, (age, age))
    # 32 persisted snapshots trigger the same periodic cleanup across all
    # supported request namespaces, not just req_*.json.
    for i in range(29):
        rid = f"req_freshsnapshot{i:04d}"
        assert store.publish(rid, "key_a", snapshot())
        assert store.persist(rid, "key_a")
    for rid in stale:
        assert not (store.root / (rid + ".json")).exists()


@pytest.mark.parametrize("columns", [
    "348.5px 348.25px 1024px",
    "minmax(0px, 1fr) 348.25px",
    "33.33% 33.33% 33.34%",
])
def test_fractional_computed_grid_columns_survive_safe_contract(columns):
    source = {"version": 1, "revision": 9, "root": {
        "tag": "div", "style": {"display": "grid", "gridTemplateColumns": columns},
        "children": [{"tag": "p", "text": "safe layout"}],
    }}
    assert validate_native_snapshot(source) == source


@pytest.mark.parametrize("columns", [
    "url(https://evil.example/x)",
    "348.5px;position:fixed",
    "100000px 100px",
    "repeat(3, auto)",
])
def test_fractional_grid_columns_still_reject_unsafe_css(columns):
    with pytest.raises(ValueError):
        validate_native_snapshot({"version": 1, "revision": 9, "root": {
            "tag": "div", "style": {"gridTemplateColumns": columns},
        }})


def test_f7c8_deep_game_asset_gallery_retains_media_and_grid():
    # 2026-10-31 req_*f7c8: 594 original nodes, 4 image assets,
    # max source DOM depth 16; the old MAX_DEPTH=14 lost the complete tree.
    root = {"tag": "div", "style": {"display": "grid", "gridTemplateColumns": "1fr 1fr"},
            "children": [{"tag": "img", "media_index": i} for i in range(4)]}
    for _ in range(17):
        root = {"tag": "div", "children": [root]}
    data = {"version": 1, "revision": 11, "root": root}
    validated = validate_native_snapshot(data)
    from app.native_content_v1 import native_layout_summary
    stats = native_layout_summary(validated, archived_assets=4)
    assert stats["images"] == 4
    assert stats["grid"] == 1
    assert stats["media_mapping_complete"] is True
    # 2a43: preserve the exact final tree beyond the former 24-level cap.
    for _ in range(21):
        root = {"tag": "div", "children": [root]}
    assert validate_native_snapshot({"version": 1, "revision": 12, "root": root})["root"] == root
    for _ in range(50):
        root = {"tag": "div", "children": [root]}
    with pytest.raises(ValueError, match="exceeds limit"):
        validate_native_snapshot({"version": 1, "revision": 12, "root": root})


def test_062f_19_archived_images_and_1800_rich_nodes_fit_complete_safe_tree():
    from app.native_content_v1 import validate_native_snapshot, native_layout_summary
    sections=[]
    for group in range(26):
        children=[{"tag":"p","text":f"GameFlow category {group} section {index}"}
                  for index in range(68)]
        if group<19:
            children.append({"tag":"img","media_index":group})
        sections.append({"tag":"div","style":{"display":"grid","gridTemplateColumns":"1fr 1fr"},
                         "children":children})
    payload={"version":1,"revision":30,"root":{"tag":"div","children":sections}}
    accepted=validate_native_snapshot(payload)
    summary=native_layout_summary(accepted,archived_assets=19)
    assert summary["nodes"]>1800
    assert summary["images"]==19
    assert summary["grid"]==26
    assert summary["media_mapping_complete"] is True
    # Raising the limit never permits silent partial tree acceptance.
    larger=[]
    for group in range(120):
        larger.append({"tag":"div","children":[{"tag":"div","children":[{"tag":"p","text":"x"} for _ in range(140)]} for part in range(2)]})
    with pytest.raises(ValueError,match="exceeds limit"):
        validate_native_snapshot({"version":1,"revision":31,
                                  "root":{"tag":"div","children":larger}})


def test_sha256_partial_mapping_preserves_only_proven_image_positions():
    from app.native_content_v1 import native_image_identity_candidates

    proof_a = "a" * 64
    proof_b = "b" * 64
    proof_c = "c" * 64
    archive = [{"sha256": "f" * 64}, {"sha256": proof_b},
               {"sha256": proof_a}, {"sha256": "e" * 64}]
    value = validate_native_snapshot({"version": 1, "revision": 1,
        "root": {"tag": "div", "children": [
            {"tag": "img", "media_index": 0, "source_sha256": proof_a},
            {"tag": "p", "text": "表格与文字必须完整保留"},
            {"tag": "img", "media_index": 1},
            {"tag": "img", "media_index": 2, "source_sha256": proof_b},
            {"tag": "img", "media_index": 3, "source_sha256": proof_c},
        ]}})
    candidates = native_image_identity_candidates(value, archive)
    assert candidates == {
        "status": "verified-sha256-partial",
        "indices": [2, None, 1, None],
        "matched_count": 2,
    }
    # Two slots showing the same exact A original MAY share the A archive
    # asset. But an independent archived B must also have a native slot;
    # otherwise the source graph is incomplete even though both A slots match.
    duplicates = validate_native_snapshot({"version": 1, "revision": 1,
        "root": {"tag": "div", "children": [
            {"tag": "img", "media_index": 0, "source_sha256": proof_a},
            {"tag": "img", "media_index": 1, "source_sha256": proof_a},
        ]}})
    assert native_image_identity_candidates(duplicates, archive) == {
        "status": "verified-sha256-partial",
        "indices": [2, 2], "matched_count": 2}
    assert native_image_identity_candidates(duplicates, [
        {"sha256": proof_a}]) == {
            "status": "verified-sha256", "indices": [0, 0]}
    identical = [{"sha256": proof_a}, {"sha256": proof_a}]
    assert native_image_identity_candidates(duplicates, identical) == {
        "status": "verified-sha256", "indices": [0, 0]}
    # Distinct source digests map by original bytes, NOT array position.
    mixed = validate_native_snapshot({"version": 1, "revision": 1,
        "root": {"tag": "div", "children": [
            {"tag": "img", "media_index": 0, "source_sha256": proof_a},
            {"tag": "img", "media_index": 1, "source_sha256": proof_b},
            {"tag": "img", "media_index": 2, "source_sha256": proof_a},
        ]}})
    assert native_image_identity_candidates(mixed, [
        {"sha256": proof_b}, {"sha256": proof_a}, {"sha256": proof_a}
    ]) == {"status": "verified-sha256", "indices": [1, 0, 1]}
    # This was the actual false verification pathway: both DOM slots
    # resolve to A, but B is an unrepresented distinct archived original.
    incorrect = native_image_identity_candidates(duplicates, [
        {"sha256": proof_a}, {"sha256": proof_b}])
    assert incorrect == {"status": "verified-sha256-partial",
                         "indices": [0, 0], "matched_count": 2}
    # Distinct archived C is equally unrepresented when the response has
    # one A slot, even if every *visible* slot had a valid byte identity.
    subset = validate_native_snapshot({"version": 1, "revision": 1,
        "root": {"tag": "img", "media_index": 0, "source_sha256": proof_a}})
    assert native_image_identity_candidates(subset, [
        {"sha256": proof_a}, {"sha256": proof_c}]) == {
            "status": "verified-sha256-partial",
            "indices": [0], "matched_count": 1}
    # A missing archive SHA cannot be promoted by matching its dimensions.
    assert native_image_identity_candidates(subset, [
        {"sha256": proof_a}, {"width": 1290, "height": 860}]) == {
            "status": "verified-sha256-partial",
            "indices": [0], "matched_count": 1}
    unknown = validate_native_snapshot({"version": 1, "revision": 1,
        "root": {"tag": "div", "children": [
            {"tag": "img", "media_index": 0, "source_sha256": proof_c},
            {"tag": "img", "media_index": 1},
        ]}})
    assert native_image_identity_candidates(unknown, archive) == {
        "status": "identity-incomplete", "indices": []}
    # No proof: dimension matching remains diagnostic and cannot be presented
    # as a byte-verified image identity.
    only_size = validate_native_snapshot({"version": 1, "revision": 1,
        "root": {"tag": "div", "children": [
            {"tag": "img", "media_index": 0,
             "intrinsic_width": 640, "intrinsic_height": 480}]}})
    assert native_image_identity_candidates(only_size,
        [{"width": 640, "height": 480}])["status"] == "unique-dimensions-unverified"


def test_native_visible_asset_projection_keeps_only_byte_verified_partial_slots():
    from app.native_content_v1 import native_visible_asset_projection

    assets = [
        "https://media.example/api/media/owner_a/token_aaaaaaaa",
        "https://media.example/api/media/owner_a/token_bbbbbbbb",
    ]
    assert native_visible_asset_projection(assets, {
        "status": "verified-sha256", "indices": [1, 0],
    }) == [assets[1], assets[0]]
    assert native_visible_asset_projection(assets, {
        "status": "verified-sha256-partial", "indices": [1, None],
        "matched_count": 1,
    }) == [assets[1], ""]
    assert native_visible_asset_projection(assets, {
        "status": "verified-sha256-partial", "indices": [None],
        "matched_count": 0,
    }) == []
    assert native_visible_asset_projection(assets, {
        "status": "identity-incomplete", "indices": [],
    }) == []
    assert native_visible_asset_projection(assets, {
        "status": "verified-sha256-partial", "indices": [99, None],
        "matched_count": 1,
    }) == []
    assert native_visible_asset_projection(assets, {
        "status": "verified-sha256-partial", "indices": [True, None],
        "matched_count": 1,
    }) == []


def test_native_image_mapping_detects_duplicate_missing_and_reordered_indices():
    from app.native_content_v1 import native_layout_summary
    def rich(*indices):
        return validate_native_snapshot({"version": 1, "revision": 40,
            "root": {"tag": "div", "children": [
                {"tag": "img", "media_index": i} for i in indices]}})
    # Previously both cases were falsely flagged complete because 2==2.
    assert native_layout_summary(rich(0, 0), archived_assets=2)["media_mapping_complete"] is False
    assert native_layout_summary(rich(0, 2), archived_assets=2)["media_mapping_complete"] is False
    # Rendering order is allowed to differ, provided each asset is unique.
    assert native_layout_summary(rich(1, 0), archived_assets=2)["media_mapping_complete"] is True
    assert native_layout_summary(rich(0, 1), archived_assets=3)["media_mapping_complete"] is False
    assert native_layout_summary(rich(), archived_assets=0)["media_mapping_complete"] is True


def test_33da_wide_assistant_reply_111_siblings_preserved_in_safe_snapshot():
    # 33da was completed, but evidence captured 2921 elements and a single
    # 111-child top-level body. Old 80-child validator left a stale snapshot.
    children = [
        {"tag": "div", "children": [
            {"tag": "p", "text": f"ceramics plan {i} section {j}"}
            for j in range(19)
        ]} for i in range(102)
    ] + [{"tag": "img", "media_index": i} for i in range(9)]
    payload = {"version": 1, "revision": 27,
               "root": {"tag": "div", "children": [
                   {"tag": "div", "children": children},
               ]}}
    accepted = validate_native_snapshot(payload)
    assert len(accepted["root"]["children"][0]["children"]) == 111
    from app.native_content_v1 import native_layout_summary
    stats = native_layout_summary(accepted, archived_assets=10)
    assert stats["nodes"] > 2000
    assert stats["images"] == 9
    # Asset mapping remains incomplete for this request (9 DOM images vs 10
    # archived assets). Never call it a verified pixel-for-pixel rendering.
    assert stats["media_mapping_complete"] is False
    payload["root"]["children"][0]["children"].extend(
        [{"tag": "p", "text": "additional section"} for _ in range(50)]
    )
    assert len(validate_native_snapshot(payload)["root"]["children"][0]["children"]) == 161
    # Genuine overflow remains hard-rejected, not silently cut off.
    payload["root"]["children"][0]["children"].extend(
        [{"tag": "p", "text": "overflow"} for _ in range(8193 - 161)]
    )
    with pytest.raises(ValueError, match="Invalid children"):
        validate_native_snapshot(payload)


def test_33da_subset_has_unique_dimension_candidates_but_no_identity_proof():
    from app.native_content_v1 import native_unique_dimension_candidates
    originals=[(900,900),(1292,860),(1290,860),(1303,860),(1200,687),(1289,860)]
    extra=[(337,450),(1290,860),(1075,860),(1024,1024)]
    # Canonical archive also includes six actual native card sizes.
    archived=[{"width":width,"height":height} for width,height in
              [extra[0],extra[2],extra[3],*originals]]
    payload={"version":1,"revision":30,"root":{"tag":"div","children":[
        {"tag":"img","media_index":i,"intrinsic_width":w,"intrinsic_height":h}
        for i,(w,h) in enumerate(originals)]}}
    saved=validate_native_snapshot(payload)
    matched=native_unique_dimension_candidates(saved,archived)
    assert matched=={"status":"unique-dimensions-unverified","indices":[3,4,5,6,7,8]}
    # A duplicate intrinsic size is ambiguous: refuse rather than guess.
    archived.append({"width":1292,"height":860})
    assert native_unique_dimension_candidates(saved,archived)["status"]=="unavailable"
    archived.pop()
    archived[4]["height"]=900
    assert native_unique_dimension_candidates(saved,archived)["status"]=="unavailable"
    with pytest.raises(ValueError,match="Incomplete image dimensions"):
        validate_native_snapshot({"version":1,"revision":1,"root":{
            "tag":"img","media_index":0,"intrinsic_width":900}})


def test_intrinsic_image_metadata_is_rejected_on_non_image_nodes():
    with pytest.raises(ValueError, match="Image reference"):
        validate_native_snapshot({"version":1,"revision":1,
                                  "root":{"tag":"div","intrinsic_width":900,
                                          "intrinsic_height":900}})


def test_17b4_more_than_3200_nodes_preserves_entire_bounded_native_tree():
    from app.native_content_v1 import validate_native_snapshot, native_layout_summary
    children=[{"tag":"div","children":[{"tag":"span","text":f"plant section {group} item {i}"}
             for i in range(80)]} for group in range(46)]
    snapshot=validate_native_snapshot({"version":1,"revision":5,
                                        "root":{"tag":"div","children":children}})
    summary=native_layout_summary(snapshot, archived_assets=0)
    assert summary["nodes"] > 3200
    assert summary["nodes"] < 6400
    assert len(snapshot["root"]["children"]) == 46
    assert snapshot["root"]["children"][-1]["children"][-1]["text"].startswith("plant section 45")


def test_3a882b_final_large_dom_fanout_keeps_order_without_synthetic_wrappers():
    from app.native_content_v1 import native_layout_summary
    # Multiple tables and raster cards under one original ChatGPT layout.
    children = [{"tag": "table", "children": [
        {"tag": "tbody", "children": [{"tag": "tr", "children": [
            {"tag": "td", "text": f"table {i}"}]}]}
    ]} for i in range(27)]
    children.extend({"tag": "img", "media_index": i} for i in range(9))
    children.extend({"tag": "p", "text": f"section {i}"} for i in range(1800))
    payload = {"version": 1, "revision": 13,
        "root": {"tag": "div", "style": {"display": "flex",
                   "flexDirection": "column"}, "children": children}}
    accepted = validate_native_snapshot(payload)
    assert accepted == payload
    assert len(accepted["root"]["children"]) == 1836
    assert accepted["root"]["children"][-1]["text"] == "section 1799"
    counts = native_layout_summary(accepted, 9)
    assert (counts["tables"], counts["images"], counts["media_mapping_complete"]) == (27, 9, True)
    # Still refuse oversized trees instead of silently trimming trailing rows.
    payload["root"]["children"].extend({"tag": "p", "text": "x"} for _ in range(8192 - 1836 + 1))
    with pytest.raises(ValueError, match="Invalid children"):
        validate_native_snapshot(payload)


def test_3a882b_terminal_diagnostics_never_equate_prior_revision_with_final():
    from app.broker import _terminal_provenance
    observed = _terminal_provenance({"diagnostics": {
        "native_capture_revision": 12,
        "native_final_capture_committed": False,
        "native_capture_failure": "structural-max-children",
        "native_structural_max_children": 1800,
    }})
    assert observed["native_capture_revision"] == 12
    assert observed["native_final_capture_committed"] is False
    assert observed["native_structural_max_children"] == 1800
    assert observed["native_capture_failure"] == "structural-max-children"



def test_public_https_citation_links_are_validated_and_legacy_projection_stays_unchanged():
    from app.native_content_v1 import native_public_v1_tree

    citation = {"tag": "a", "href": "https://example.org/reports/2026", "children": [
        {"tag": "span", "text": "来源：年度报告"},
    ]}
    safe = validate_native_snapshot({"version": 1, "revision": 1, "root": citation})
    assert safe["root"]["href"] == citation["href"]
    legacy = native_public_v1_tree(safe["root"])
    assert legacy["tag"] == "span"
    assert "href" not in legacy
    assert legacy["children"][0]["text"] == "来源：年度报告"


@pytest.mark.parametrize("href", [
    "javascript:alert(1)",
    "http://example.org/insecure",
    "https://127.0.0.1/admin",
    "https://localhost/admin",
    "https://user:pass@example.org/private",
    "https://example.org:8443/private",
    "https://worker.internal/private",
    "https://chatgpt.com/backend-api/session",
    "https://example.test/private",
    "https://example.org/\nheader",
])
def test_citation_links_reject_active_private_and_non_https_targets(href):
    with pytest.raises(ValueError):
        validate_native_snapshot({"version": 1, "revision": 1,
            "root": {"tag": "a", "href": href, "text": "source"}})


def test_non_anchor_nodes_cannot_smuggle_link_targets():
    with pytest.raises(ValueError):
        validate_native_snapshot({"version": 1, "revision": 1,
            "root": {"tag": "div", "href": "https://example.org"}})



def test_extended_mathml_matrix_and_fenced_expression_nodes_are_preserved():
    tree = {
        "tag": "math",
        "children": [
            {"tag": "mtable", "children": [
                {"tag": "mtr", "children": [
                    {"tag": "mtd", "children": [
                        {"tag": "mrow", "children": [
                            {"tag": "mi", "text": "a"},
                            {"tag": "mo", "text": "+"},
                            {"tag": "mi", "text": "b"},
                        ]},
                    ]},
                ]},
            ]},
            {"tag": "mfenced", "children": [
                {"tag": "mphantom", "children": [{"tag": "mn", "text": "0"}]},
            ]},
        ],
    }
    safe = validate_native_snapshot({"version": 1, "revision": 9, "root": tree})
    assert safe["root"]["children"][0]["tag"] == "mtable"
    assert safe["root"]["children"][1]["tag"] == "mfenced"


def test_mathml_presentation_attributes_roundtrip_and_legacy_projection(tmp_path):
    from app.native_content_v1 import native_public_v1_tree

    document = {
        "version": 1,
        "revision": 12,
        "root": {
            "tag": "math",
            "math_attrs": {
                "display": "block",
                "displaystyle": "true",
                "scriptlevel": "0",
                "mathvariant": "normal",
                "mathsize": "1.25em",
            },
            "children": [
                {
                    "tag": "mfrac",
                    "math_attrs": {"linethickness": "0.08em", "bevelled": "false"},
                    "children": [
                        {"tag": "mi", "text": "x"},
                        {"tag": "mi", "text": "y"},
                    ],
                },
                {
                    "tag": "mo",
                    "math_attrs": {
                        "stretchy": "true", "largeop": "true",
                        "lspace": "0.2em", "rspace": "0.2em",
                    },
                    "text": "∑",
                },
                {
                    "tag": "mtable",
                    "math_attrs": {
                        "columnalign": "left center",
                        "rowspacing": "0.5em 1em",
                        "columnspacing": "0.7em 0.7em",
                        "frame": "solid",
                        "equalrows": "true",
                        "columnwidth": "auto auto",
                    },
                    "children": [{
                        "tag": "mtr",
                        "math_attrs": {"rowalign": "center"},
                        "children": [{
                            "tag": "mtd",
                            "math_attrs": {"columnspan": "2", "rowspan": "2", "columnalign": "center"},
                            "children": [{"tag": "mrow", "children": [{"tag": "mi", "text": "a"}]}],
                        }],
                    }],
                },
                {
                    "tag": "mfenced",
                    "math_attrs": {"open": "(", "close": ")", "separators": ",;"},
                    "children": [{"tag": "mi", "text": "z"}],
                },
                {
                    "tag": "annotation",
                    "math_attrs": {"encoding": "application/x-tex"},
                    "text": r"\frac{x}{y}",
                },
            ],
        },
    }
    safe = validate_native_snapshot(document)
    assert safe == document
    store = NativeContentStore(tmp_path)
    assert store.publish("req_mathattrs_12345", "owner", document)
    assert store.persist("req_mathattrs_12345", "owner")
    assert NativeContentStore(tmp_path).get("req_mathattrs_12345", "owner") == safe

    public = native_public_v1_tree(safe["root"])

    def assert_no_math_attrs(node):
        assert "math_attrs" not in node
        for child in node.get("children", []):
            assert_no_math_attrs(child)

    assert public["tag"] == "span"
    assert_no_math_attrs(public)


@pytest.mark.parametrize("tag,attrs", [
    ("math", {"onclick": "alert(1)"}),
    ("math", {"scriptlevel": "999"}),
    ("math", {"mathsize": "1.25em;position:fixed"}),
    ("math", {"mathsize": "-1em"}),
    ("math", {"mathsize": "thinmathspace"}),
    ("math", {"mathsize": "auto"}),
    ("mo", {"stretchy": "yes"}),
    ("mo", {"lspace": "0.2em;position:fixed"}),
    ("mfrac", {"linethickness": "0.2em;url(https://evil.invalid)"}),
    ("mtable", {"columnalign": "left;position:fixed"}),
    ("mtable", {"columnwidth": "auto url(https://evil.invalid)"}),
    ("mtd", {"rowspan": "999"}),
    ("annotation", {"encoding": "text/html"}),
    ("mfenced", {"open": "<script>"}),
    ("mi", {"mathcolor": "url(https://evil.invalid/pixel)"}),
    ("div", {"stretchy": "true"}),
])
def test_mathml_presentation_attributes_reject_unsafe_values_and_scopes(tag, attrs):
    with pytest.raises(ValueError, match="MathML attributes"):
        validate_native_snapshot({
            "version": 1,
            "revision": 1,
            "root": {"tag": tag, "math_attrs": attrs},
        })


def test_native_interactive_controls_validate_and_legacy_projection_is_inert():
    from app.native_content_v1 import native_public_v1_tree

    doc = {"version": 1, "revision": 7, "root": {"tag": "div", "children": [
        {"tag": "details", "control": {"kind": "disclosure", "open": True},
         "children": [
             {"tag": "summary", "text": "展开计算步骤"},
             {"tag": "p", "text": "第一步：整理数据"},
         ]},
        {"tag": "input", "control": {
            "kind": "checkbox", "label": "包含税费", "disabled": False, "checked": True,
        }},
        {"tag": "input", "control": {
            "kind": "radio", "label": "按月统计", "disabled": False,
            "checked": True, "group": "period",
        }},
        {"tag": "input", "control": {
            "kind": "range", "label": "透明度", "disabled": False,
            "min": 0, "max": 100, "step": 5, "value": 45,
        }},
        {"tag": "select", "control": {
            "kind": "select", "label": "图表类型", "disabled": False, "selected": "bar",
        }, "children": [
            {"tag": "option", "text": "柱状图", "control": {
                "kind": "option", "value": "bar", "disabled": False, "selected": True,
            }},
            {"tag": "option", "text": "折线图", "control": {
                "kind": "option", "value": "line", "disabled": False, "selected": False,
            }},
        ]},
        {"tag": "button", "control": {
            "kind": "copy", "label": "复制代码", "text": "print('hello')\n",
        }},
    ]}}
    validated = validate_native_snapshot(doc)
    assert validated == doc
    legacy = native_public_v1_tree(validated["root"])
    pending = [legacy]
    while pending:
        item = pending.pop()
        assert "control" not in item
        assert item["tag"] not in {"details", "summary", "input", "select", "option", "button"}
        pending.extend(item.get("children") or [])
    assert legacy["children"][1] == {"tag": "span", "text": "包含税费"}
    assert legacy["children"][4]["tag"] == "span"
    assert legacy["children"][5] == {"tag": "span", "text": "复制代码"}


@pytest.mark.parametrize("root", [
    {"tag": "button", "control": {"kind": "execute", "label": "运行", "text": "code"}},
    {"tag": "input", "control": {"kind": "text", "label": "输入密码", "disabled": False}},
    {"tag": "input", "control": {"kind": "checkbox", "label": "勾选", "disabled": False, "checked": "yes"}},
    {"tag": "input", "control": {"kind": "radio", "label": "选项", "disabled": False,
                                  "checked": False, "group": "unsafe group"}},
    {"tag": "input", "control": {"kind": "range", "label": "值", "disabled": False,
                                  "min": 10, "max": 1, "step": 0, "value": 5}},
    {"tag": "select", "control": {"kind": "select", "label": "选择", "disabled": False,
                                   "selected": "missing"},
     "children": [{"tag": "option", "text": "A", "control": {
         "kind": "option", "value": "a", "disabled": False, "selected": True,
     }}]},
    {"tag": "option", "text": "A", "control": {
        "kind": "option", "value": "a", "disabled": False, "selected": True,
    }},
    {"tag": "summary", "text": "孤立摘要"},
    {"tag": "button", "control": {"kind": "copy", "label": "复制", "text": "x"*150001}},
])
def test_native_interactive_controls_reject_unsafe_or_incomplete_shapes(root):
    with pytest.raises(ValueError):
        validate_native_snapshot({"version": 1, "revision": 1, "root": root})


def test_legacy_native_controls_are_normalized_when_durable_snapshot_is_read(tmp_path):
    request_id = "req_legacy123456"
    old_snapshot = {"version": 1, "revision": 3, "root": {"tag": "div", "children": [
        {"tag": "details", "open": True, "children": [
            {"tag": "summary", "text": "展开旧内容"},
            {"tag": "p", "text": "旧版折叠内容"},
        ]},
        {"tag": "details", "children": [
            {"tag": "p", "text": "旧版没有 summary 的内容"},
        ]},
        {"tag": "button", "text": "复制代码", "action": "copy-text",
         "action_value": "print('legacy')\n"},
    ]}}
    store = NativeContentStore(tmp_path)
    path = store.root / (request_id + ".json")
    path.write_text(json.dumps({"owner": "legacy-owner", "snapshot": old_snapshot}),
                    encoding="utf-8")

    loaded = store.get(request_id, "legacy-owner")
    assert loaded is not None
    children = loaded["root"]["children"]
    assert children[0]["control"] == {"kind": "disclosure", "open": True}
    assert children[0]["children"][0]["tag"] == "summary"
    assert children[1]["control"] == {"kind": "disclosure", "open": False}
    assert children[1]["children"][0]["tag"] == "p"
    assert children[2]["control"] == {
        "kind": "copy", "label": "复制代码", "text": "print('legacy')\n",
    }
    assert "open" not in children[0]
    assert "action" not in children[2] and "action_value" not in children[2]


def test_native_select_enforces_option_cap_and_disclosure_summary_uniqueness():
    options = [
        {"tag": "option", "text": f"Option {index}", "control": {
            "kind": "option", "value": f"v{index}", "disabled": False,
            "selected": index == 0,
        }}
        for index in range(65)
    ]
    with pytest.raises(ValueError, match="64 option"):
        validate_native_snapshot({"version": 1, "revision": 1, "root": {
            "tag": "select", "control": {
                "kind": "select", "label": "Choose", "disabled": False, "selected": "v0",
            }, "children": options,
        }})

    empty_disclosure = validate_native_snapshot({
        "version": 1, "revision": 1, "root": {
            "tag": "details", "control": {"kind": "disclosure", "open": False},
        },
    })
    assert empty_disclosure["root"]["children"] == []

    with pytest.raises(ValueError, match="at most one leading summary"):
        validate_native_snapshot({"version": 1, "revision": 1, "root": {
            "tag": "details", "control": {"kind": "disclosure", "open": True},
            "children": [
                {"tag": "summary", "text": "First"},
                {"tag": "summary", "text": "Second"},
                {"tag": "p", "text": "Content"},
            ],
        }})


def test_svg_chart_titles_and_descriptions_survive_native_and_legacy_validation():
    from app.native_content_v1 import native_public_v1_tree

    chart = {"version": 1, "revision": 9, "root": {
        "tag": "svg", "attrs": {"viewBox": "0 0 640 320"},
        "children": [
            {"tag": "title", "text": "季度收入趋势"},
            {"tag": "desc", "text": "按季度展示收入变化"},
            {"tag": "path", "attrs": {"d": "M0 0 L640 320", "stroke": "#123456"}},
        ],
    }}
    value = validate_native_snapshot(chart)
    assert value == chart
    assert value["root"]["children"][0]["text"] == "季度收入趋势"
    assert value["root"]["children"][1]["text"] == "按季度展示收入变化"
    legacy = native_public_v1_tree(value["root"])
    assert legacy["tag"] == "span"
    assert legacy["children"][0] == {"tag": "span", "text": "季度收入趋势"}

def test_canvas_raster_is_pixel_only_bounded_and_private_to_web_chat(tmp_path):
    import base64
    import io
    from PIL import Image, PngImagePlugin
    from app.native_content_v1 import native_public_v1_tree, native_image_identity_candidates

    image = Image.new("RGBA", (2, 2), "white")
    image.putpixel((0, 0), (255, 0, 0, 255))
    def encode(image, **kwargs):
        stream = io.BytesIO()
        image.save(stream, "PNG", **kwargs)
        return base64.b64encode(stream.getvalue()).decode()
    raster = {"tag": "canvas_raster", "width": 2, "height": 2, "png": encode(image)}
    payload = {"version": 1, "revision": 1, "root": {"tag": "div", "children": [raster]}}
    validated = validate_native_snapshot(payload)
    assert validate_native_snapshot(validated) == validated
    assert "png" not in json.dumps(native_public_v1_tree(validated["root"]))
    assert native_image_identity_candidates(validated, [])["status"] != "verified-sha256"
    store = NativeContentStore(tmp_path)
    assert store.publish("req_canvas_raster_12345", "owner-key", validated)
    assert store.persist("req_canvas_raster_12345", "owner-key")
    reopened = NativeContentStore(tmp_path)
    assert reopened.get("req_canvas_raster_12345", "owner-key") == validated
    assert reopened.get("req_canvas_raster_12345", "other-key") is None
    text = PngImagePlugin.PngInfo()
    text.add_text("secret", "private metadata")
    for bad in (
        {**raster, "width": 3},
        {**raster, "png": encode(Image.new("RGBA", (2, 2), "white"))},
        {**raster, "png": encode(image, pnginfo=text)},
        {**raster, "png": base64.b64encode(b"<svg/>").decode()},
        {**raster, "url": "https://example.invalid"},
    ):
        with pytest.raises(ValueError):
            validate_native_snapshot({**payload, "root": bad})
    with pytest.raises(ValueError):
        validate_native_snapshot({**payload, "root": {"tag": "div", "children": [raster]*5}})


def test_hd_canvas_raster_and_aggregate_pixel_budget():
    import base64
    import io
    from PIL import Image
    image=Image.new("RGBA",(4096,2048),"white")
    image.putpixel((0,0),(255,0,0,255))
    stream=io.BytesIO()
    image.save(stream,"PNG")
    raster={"tag":"canvas_raster","width":4096,"height":2048,
            "png":base64.b64encode(stream.getvalue()).decode()}
    payload={"version":1,"revision":1,"root":{"tag":"div","children":[raster]}}
    assert validate_native_snapshot(payload)["root"]["children"][0]["width"]==4096
    with pytest.raises(ValueError,match="pixel budget"):
        validate_native_snapshot({**payload,"root":{"tag":"div","children":[raster,raster]}})
    with pytest.raises(ValueError,match="bounds"):
        validate_native_snapshot({**payload,"root":{**raster,"width":4097}})


def test_native_aria_listbox_group_schema_and_selection_invariants():
    from app.native_content_v1 import native_public_v1_tree

    group="lb_1"
    def option(index,label,selected=False):
        return {"tag":"button","interaction_id":f"nc_4_{index}",
            "control":{"kind":"listbox_option","label":label,"disabled":False,
                "selected":selected,"group":group}}
    snapshot={"version":1,"revision":4,"root":{"tag":"div","children":[{
        "tag":"div","control":{"kind":"listbox","label":"Payment method",
            "disabled":False,"group":group},
        "children":[option(1,"Credit card",True),option(2,"Digital wallet")],
    }]}}
    validated=validate_native_snapshot(snapshot)
    assert validated==snapshot
    legacy=native_public_v1_tree(validated["root"])
    assert legacy["children"][0]["tag"]=="div"
    assert legacy["children"][0]["children"]==[
        {"tag":"span","text":"Credit card"},{"tag":"span","text":"Digital wallet"}]

    duplicate=json.loads(json.dumps(snapshot))
    duplicate["root"]["children"][0]["children"][1]["control"]["selected"]=True
    with pytest.raises(ValueError,match="multiple selected"):
        validate_native_snapshot(duplicate)

    orphan=json.loads(json.dumps(snapshot))
    orphan["root"]["children"][0]["children"][1]["control"]["group"]="lb_2"
    with pytest.raises(ValueError,match="outside its listbox"):
        validate_native_snapshot(orphan)

    missing_id=json.loads(json.dumps(snapshot))
    missing_id["root"]["children"][0]["children"][0].pop("interaction_id")
    with pytest.raises(ValueError,match="interaction ID"):
        validate_native_snapshot(missing_id)

    disabled=json.loads(json.dumps(snapshot))
    disabled["root"]["children"][0]["control"]["disabled"]=True
    with pytest.raises(ValueError,match="disabled listbox"):
        validate_native_snapshot(disabled)

    empty={"version":1,"revision":4,"root":{"tag":"div","children":[{
        "tag":"div","control":{"kind":"listbox","label":"Payment method",
            "disabled":False,"group":"lb_1"},"children":[],
    }]}}
    with pytest.raises(ValueError,match="1 to 64"):
        validate_native_snapshot(empty)


def test_native_custom_action_and_aria_toggle_control_schema():
    import pytest
    from app.native_content_v1 import validate_native_snapshot

    snapshot = {
        "version": 1, "revision": 1,
        "root": {"tag": "div", "children": [
            {"tag": "button", "interaction_id": "nc_1_1",
             "control": {"kind": "action", "label": "Next month", "disabled": False}},
            {"tag": "button", "interaction_id": "nc_1_2",
             "control": {"kind": "toggle", "label": "Show details", "disabled": False,
                         "pressed": False, "role": "checkbox"}},
            {"tag": "button", "interaction_id": "nc_1_3",
             "control": {"kind": "toggle", "label": "Compact view", "disabled": False,
                         "pressed": True, "role": "switch"}},
        ]},
    }
    validated = validate_native_snapshot(snapshot)
    assert validated["root"]["children"][0]["control"]["kind"] == "action"
    assert validated["root"]["children"][1]["control"]["role"] == "checkbox"
    assert validated["root"]["children"][2]["control"]["role"] == "switch"

    invalid_role = {
        **snapshot,
        "root": {"tag": "div", "children": [
            {"tag": "button", "interaction_id": "nc_1_1",
             "control": {"kind": "toggle", "label": "Invalid", "disabled": False,
                         "pressed": False, "role": "button"}}
        ]},
    }
    with pytest.raises(ValueError, match="Invalid native toggle control"):
        validate_native_snapshot(invalid_role)

    invalid_action = {
        **snapshot,
        "root": {"tag": "div", "children": [
            {"tag": "button", "interaction_id": "nc_1_1",
             "control": {"kind": "action", "label": "", "disabled": False}}
        ]},
    }
    with pytest.raises(ValueError, match="Invalid native action button"):
        validate_native_snapshot(invalid_action)


def test_live_only_canvas_surface_is_bounded_and_private():
    from app.native_content_v1 import native_public_v1_tree

    payload = {
        "version": 1, "revision": 21,
        "root": {"tag": "div", "children": [
            {"tag": "canvas_surface", "width": 1280, "height": 720, "surface_id": 2},
        ]},
    }
    validated = validate_native_snapshot(payload)
    surface = validated["root"]["children"][0]
    assert surface == {
        "tag": "canvas_surface", "width": 1280, "height": 720, "surface_id": 2,
    }
    assert native_public_v1_tree(surface) == {
        "tag": "span", "text": "[Canvas preview available in Web Chat]",
    }

    duplicate = {
        "version": 1, "revision": 22,
        "root": {"tag": "div", "children": [
            {"tag": "canvas_surface", "width": 640, "height": 360, "surface_id": 1},
            {"tag": "canvas_surface", "width": 640, "height": 360, "surface_id": 1},
        ]},
    }
    with pytest.raises(ValueError, match="Invalid live canvas surface"):
        validate_native_snapshot(duplicate)

    invalid = {
        "version": 1, "revision": 23,
        "root": {"tag": "div", "children": [
            {"tag": "canvas_surface", "width": 1, "height": 360, "surface_id": 0},
        ]},
    }
    with pytest.raises(ValueError, match="Invalid live canvas surface"):
        validate_native_snapshot(invalid)


def test_custom_aria_radio_group_namespace():
    node={"tag":"input","interaction_id":"nc_1_1","control":{"kind":"radio","label":"Annual",
          "disabled":False,"checked":True,"group":"aria:1"}}
    doc={"version":1,"revision":1,"root":{"tag":"div","children":[node]}}
    assert validate_native_snapshot(doc)["root"]["children"][0]["control"]["group"]=="aria:1"
    for invalid in ["aria:0","aria:12345","aria:foo","aria:1/2"]:
        node["control"]["group"]=invalid
        with pytest.raises(ValueError):
            validate_native_snapshot(doc)


def test_custom_aria_radio_rejects_multiple_selected_options():
    def radio(n):
        return {"tag":"input","interaction_id":f"nc_1_{n}","control":{"kind":"radio","label":str(n),
            "disabled":False,"checked":True,"group":"aria:1"}}
    with pytest.raises(ValueError,match="multiple selected"):
        validate_native_snapshot({"version":1,"revision":1,"root":{"tag":"div","children":[radio(1),radio(2)]}})


def test_custom_disclosure_control_is_typed_without_arbitrary_target():
    node={"tag":"button","interaction_id":"nc_1_1","control":{"kind":"toggle","role":"disclosure",
          "label":"Details","disabled":False,"pressed":False}}
    doc={"version":1,"revision":1,"root":{"tag":"div","children":[node]}}
    assert validate_native_snapshot(doc)["root"]["children"][0]["control"]["role"]=="disclosure"
    node["control"]["target"]="arbitrary-dom-id"
    with pytest.raises(ValueError):
        validate_native_snapshot(doc)


def test_native_aria_tree_schema_selection_and_group_invariants():
    group="tr_31"
    def item(index,label,*,selected=False,level=1,pos=1,size=1,expanded=False,expandable=False):
        return {"tag":"button","interaction_id":f"nc_31_{index}","control":{
            "kind":"treeitem","label":label,"disabled":False,"selected":selected,
            "expanded":expanded,"expandable":expandable,"group":group,"multiselectable":False,
            "level":level,"posinset":pos,"setsize":size,
        }}
    payload={"version":1,"revision":31,"root":{"tag":"div","children":[{
        "tag":"div","control":{"kind":"tree","label":"Files","disabled":False,
            "group":group,"multiselectable":False},
        "children":[item(1,"src",selected=True,level=1,pos=1,size=2,expanded=True,expandable=True),
                    item(2,"index.ts",level=2,pos=1,size=1),
                    item(3,"README.md",level=1,pos=2,size=2)],
    }]}}
    assert validate_native_snapshot(payload)==payload

    multiple=json.loads(json.dumps(payload))
    multiple["root"]["children"][0]["children"][1]["control"]["selected"]=True
    with pytest.raises(ValueError,match="multiple selected"):
        validate_native_snapshot(multiple)

    mismatched=json.loads(json.dumps(payload))
    mismatched["root"]["children"][0]["children"][1]["control"]["group"]="tr_32"
    with pytest.raises(ValueError,match="does not match"):
        validate_native_snapshot(mismatched)

    enabled_child=json.loads(json.dumps(payload))
    enabled_child["root"]["children"][0]["control"]["disabled"]=True
    with pytest.raises(ValueError,match="does not match"):
        validate_native_snapshot(enabled_child)

    missing_interaction=json.loads(json.dumps(payload))
    missing_interaction["root"]["children"][0]["children"][0].pop("interaction_id")
    with pytest.raises(ValueError,match="interaction ID"):
        validate_native_snapshot(missing_interaction)

    empty=json.loads(json.dumps(payload))
    empty["root"]["children"][0]["children"]=[]
    with pytest.raises(ValueError,match="1 to 128"):
        validate_native_snapshot(empty)

    orphan=json.loads(json.dumps(payload))
    orphan["root"]["children"].append(item(4,"orphan",level=1,pos=1,size=1))
    with pytest.raises(ValueError,match="must belong"):
        validate_native_snapshot(orphan)


def test_native_aria_treegrid_schema_preserves_nested_rows_and_cell_identity():
    group="tgr_51"
    def cell(index,label,row,col,*,selected=False,role="gridcell"):
        return {"tag":"button","interaction_id":f"nc_51_{index}","control":{
            "kind":"treegridcell","label":label,"disabled":False,"selected":selected,
            "group":group,"multiselectable":False,"role":role,"rowindex":row,"colindex":col,
        }}
    def row(index,level,*,expanded=False,expandable=False,selected=False,cells=None,disabled=False):
        return {"tag":"div","control":{"kind":"treegridrow","group":group,"rowindex":index,
            "level":level,"expanded":expanded,"expandable":expandable,"selected":selected,
            "disabled":disabled,"colcount":2},"children":cells or []}
    payload={"version":1,"revision":51,"root":{"tag":"div","children":[{
        "tag":"div","control":{"kind":"treegrid","label":"Project tasks","disabled":False,
            "group":group,"multiselectable":False,"rowcount":2,"colcount":2},
        "children":[
            row(1,1,expanded=True,expandable=True,selected=True,cells=[
                cell(1,"src",1,1,selected=True,role="rowheader"),cell(2,"Open",1,2)]),
            row(2,2,cells=[cell(3,"index.ts",2,1,role="rowheader"),cell(4,"Assigned",2,2)]),
        ],
    }]}}
    assert validate_native_snapshot(payload)==payload

    duplicate_row=json.loads(json.dumps(payload))
    duplicate_row["root"]["children"][0]["children"][1]["control"]["rowindex"]=1
    for cell_node in duplicate_row["root"]["children"][0]["children"][1]["children"]:
        cell_node["control"]["rowindex"]=1
    with pytest.raises(ValueError,match="Duplicate native ARIA treegrid row position"):
        validate_native_snapshot(duplicate_row)

    mismatched_cell=json.loads(json.dumps(payload))
    mismatched_cell["root"]["children"][0]["children"][1]["children"][0]["control"]["rowindex"]=3
    with pytest.raises(ValueError,match="does not match its row"):
        validate_native_snapshot(mismatched_cell)

    disabled_row=json.loads(json.dumps(payload))
    disabled_row["root"]["children"][0]["children"][0]["control"]["disabled"]=True
    with pytest.raises(ValueError,match="does not match its row"):
        validate_native_snapshot(disabled_row)

    invalid_expansion=json.loads(json.dumps(payload))
    invalid_expansion["root"]["children"][0]["children"][0]["control"]["expandable"]=False
    with pytest.raises(ValueError,match="Invalid native ARIA treegrid row"):
        validate_native_snapshot(invalid_expansion)

    orphan_cell=json.loads(json.dumps(payload))
    orphan_cell["root"]["children"][0]["children"].append(cell(5,"orphan",2,1))
    with pytest.raises(ValueError,match="typed rows"):
        validate_native_snapshot(orphan_cell)

    multi_selected=json.loads(json.dumps(payload))
    multi_selected["root"]["children"][0]["children"][1]["control"]["selected"]=True
    with pytest.raises(ValueError,match="multiple selected rows"):
        validate_native_snapshot(multi_selected)


def test_native_aria_grid_schema_positions_and_selection_invariants():
    group="gr_41"
    def cell(index,label,row,col,*,selected=False,role="gridcell",multiselectable=False):
        return {"tag":"button","interaction_id":f"nc_41_{index}","control":{
            "kind":"gridcell","label":label,"disabled":False,"selected":selected,
            "group":group,"multiselectable":multiselectable,"role":role,
            "rowindex":row,"colindex":col,
        }}
    payload={"version":1,"revision":41,"root":{"tag":"div","children":[{
        "tag":"div","control":{"kind":"grid","label":"Tasks","disabled":False,
            "group":group,"multiselectable":False,"rowcount":2,"colcount":2},
        "children":[cell(1,"Open",1,1,selected=True),cell(2,"Assigned",1,2),cell(3,"Closed",2,1)],
    }]}}
    assert validate_native_snapshot(payload)==payload

    multiple=json.loads(json.dumps(payload))
    multiple["root"]["children"][0]["children"][1]["control"]["selected"]=True
    with pytest.raises(ValueError,match="multiple selected cells"):
        validate_native_snapshot(multiple)

    duplicate=json.loads(json.dumps(payload))
    duplicate["root"]["children"][0]["children"][1]["control"]["colindex"]=1
    with pytest.raises(ValueError,match="Duplicate native ARIA grid cell position"):
        validate_native_snapshot(duplicate)

    mismatch=json.loads(json.dumps(payload))
    mismatch["root"]["children"][0]["children"][1]["control"]["group"]="gr_42"
    with pytest.raises(ValueError,match="does not match its grid"):
        validate_native_snapshot(mismatch)

    out_of_bounds=json.loads(json.dumps(payload))
    out_of_bounds["root"]["children"][0]["children"][2]["control"]["rowindex"]=3
    with pytest.raises(ValueError,match="does not match its grid"):
        validate_native_snapshot(out_of_bounds)

    missing_id=json.loads(json.dumps(payload))
    missing_id["root"]["children"][0]["children"][0].pop("interaction_id")
    with pytest.raises(ValueError,match="interaction ID"):
        validate_native_snapshot(missing_id)

    orphan=json.loads(json.dumps(payload))
    orphan["root"]["children"].append(cell(4,"Orphan",2,2))
    with pytest.raises(ValueError,match="must belong"):
        validate_native_snapshot(orphan)

    multi=json.loads(json.dumps(payload))
    multi["root"]["children"][0]["control"]["multiselectable"]=True
    for entry in multi["root"]["children"][0]["children"]:
        entry["control"]["multiselectable"]=True
    multi["root"]["children"][0]["children"][1]["control"]["selected"]=True
    assert validate_native_snapshot(multi)==multi



def test_native_external_dialog_portal_requires_a_unique_verified_trigger():
    payload = {
        "version": 1, "revision": 31,
        "root": {"tag": "div", "children": [
            {"tag": "button", "interaction_id": "nc_31_1", "control": {
                "kind": "toggle", "label": "More actions", "disabled": False,
                "pressed": True, "role": "disclosure", "popup_kind": "dialog",
            }},
            {"tag": "div", "control": {
                "kind": "dialog", "label": "Export options", "modal": True,
                "open": True, "source_id": "portal-export-dialog",
                "trigger_interaction_id": "nc_31_1",
            }, "children": [
                {"tag": "button", "interaction_id": "nc_31_2", "control": {
                    "kind": "action", "label": "Confirm export", "disabled": False,
                }},
            ]},
        ]},
    }
    validated = validate_native_snapshot(payload)
    dialog = validated["root"]["children"][1]
    assert dialog["control"]["trigger_interaction_id"] == "nc_31_1"
    assert dialog["children"][0]["control"]["label"] == "Confirm export"

    orphan = json.loads(json.dumps(payload))
    orphan["root"]["children"][1]["control"]["trigger_interaction_id"] = "nc_31_9"
    with pytest.raises(ValueError, match="popup trigger"):
        validate_native_snapshot(orphan)

    duplicate = json.loads(json.dumps(payload))
    duplicate_dialog = json.loads(json.dumps(duplicate["root"]["children"][1]))
    duplicate_dialog["children"] = []
    duplicate["root"]["children"].append(duplicate_dialog)
    duplicate["root"]["children"][2]["control"]["trigger_interaction_id"] = "nc_31_1"
    with pytest.raises(ValueError, match="referenced more than once"):
        validate_native_snapshot(duplicate)

    invalid_popup = json.loads(json.dumps(payload))
    invalid_popup["root"]["children"][0]["control"]["popup_kind"] = "menu"
    with pytest.raises(ValueError, match="toggle control"):
        validate_native_snapshot(invalid_popup)


def test_native_dialog_text_input_is_bounded_and_scoped_to_verified_portal():
    from app.native_content_v1 import native_public_v1_tree

    trigger_id = "nc_72_1"
    dialog_id = "portal-search-dialog"
    text_input = {
        "tag": "input", "interaction_id": "nc_72_2",
        "control": {
            "kind": "text", "label": "Search terms", "disabled": False,
            "input_type": "text", "value": "quarterly revenue", "max_length": 64,
            "dialog_source_id": dialog_id,
        },
    }
    payload = {
        "version": 1, "revision": 72,
        "root": {"tag": "div", "children": [
            {"tag": "button", "interaction_id": trigger_id, "control": {
                "kind": "toggle", "label": "Open search", "disabled": False,
                "pressed": True, "role": "disclosure", "popup_kind": "dialog",
            }},
            {"tag": "div", "control": {
                "kind": "dialog", "label": "Search", "modal": True, "open": True,
                "source_id": dialog_id, "trigger_interaction_id": trigger_id,
            }, "children": [
                {"tag": "div", "children": [text_input]},
            ]},
        ]},
    }
    validated = validate_native_snapshot(payload)
    public = native_public_v1_tree(validated["root"])
    assert "quarterly revenue" not in json.dumps(public)
    assert public["children"][1]["children"][0]["children"][0]["text"] == "Search terms"

    orphan = json.loads(json.dumps(payload))
    orphan["root"]["children"][1]["children"][0]["children"][0]["control"]["dialog_source_id"] = "other-dialog"
    with pytest.raises(ValueError, match="outside its verified dialog"):
        validate_native_snapshot(orphan)

    too_long = json.loads(json.dumps(payload))
    too_long["root"]["children"][1]["children"][0]["children"][0]["control"]["value"] = "x" * 65
    with pytest.raises(ValueError, match="dialog text input value"):
        validate_native_snapshot(too_long)

    password = json.loads(json.dumps(payload))
    password["root"]["children"][1]["children"][0]["children"][0]["control"]["input_type"] = "password"
    with pytest.raises(ValueError, match="Unsupported dialog text input type"):
        validate_native_snapshot(password)

    outside = json.loads(json.dumps(payload))
    outside["root"]["children"][1]["children"][0]["children"] = []
    outside["root"]["children"].append(text_input)
    with pytest.raises(ValueError, match="outside its verified dialog"):
        validate_native_snapshot(outside)


def test_native_table_caption_stays_under_its_table_with_safe_placement():
    payload = snapshot()
    caption = {"tag": "caption", "text": "Quarterly totals", "style": {"captionSide": "bottom"}}
    table = {"tag": "table", "children": [
        caption, {"tag": "tbody", "children": [{"tag": "tr", "children": [{"tag": "td", "text": "42"}]}]},
    ]}
    payload["root"]["children"] = [table]
    assert validate_native_snapshot(payload)["root"]["children"][0]["children"][0] == caption
    caption["style"]["captionSide"] = "unexpected"
    with pytest.raises(ValueError, match="Unsupported CSS property"):
        validate_native_snapshot(payload)
    caption["style"]["captionSide"] = "top"
    table["style"] = {"captionSide": "top"}
    with pytest.raises(ValueError, match="Unsupported CSS property"):
        validate_native_snapshot(payload)
    del table["style"]
    table["children"].append(dict(caption))
    with pytest.raises(ValueError, match="at most one caption"):
        validate_native_snapshot(payload)
    table["children"].pop()
    payload["root"]["children"].append(caption)
    with pytest.raises(ValueError, match="directly to a table"):
        validate_native_snapshot(payload)

def test_native_heading_levels_five_and_six_are_inert_semantic_nodes():
    payload={"version":1,"revision":98,"root":{"tag":"div","children":[
        {"tag":"h5","text":"Level five","style":{"width":"800px"}},
        {"tag":"h6","children":[{"tag":"strong","text":"Level six"}]},
    ]}}
    assert validate_native_snapshot(payload) == payload
    payload["root"]["children"][0]["children"]=[{"tag":"script","text":"unsupported"}]
    with pytest.raises(ValueError):
        validate_native_snapshot(payload)



def test_native_inert_deletion_markup_preserves_inline_structure():
    payload={"version":1,"revision":99,"root":{"tag":"div","children":[
        {"tag":"p","children":[{"tag":"span","text":"Before "},
            {"tag":"del","text":"old","style":{"textDecorationLine":"line-through"}},
            {"tag":"span","text":" and "},
            {"tag":"s","children":[{"tag":"strong","text":"obsolete"}]},
            {"tag":"span","text":" after."},
        ]},
    ]}}
    assert validate_native_snapshot(payload) == payload
    payload["root"]["children"][0]["children"][1]["children"]=[{"tag":"script","text":"unsupported"}]
    with pytest.raises(ValueError):
        validate_native_snapshot(payload)
