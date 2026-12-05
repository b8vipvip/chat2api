from __future__ import annotations

import asyncio
import base64
import socket
import threading
import time
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

import uvicorn
from playwright.sync_api import sync_playwright

from app.config import Settings
from app.main import create_app
from app.control_plane_v1_patch import install_control_plane_v1
from app.user_console_v104_patch import install_user_console_v104_patch
from app.web_chat_integration_v1 import install_web_chat_features_v1


def _free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


def test_web_chat_mathml_and_katex_layout_in_chromium_firefox_webkit(tmp_path: Path) -> None:
    port = _free_port()
    base_url = f"http://127.0.0.1:{port}"
    app = create_app(Settings(
        CHAT2API_DATA_DIR=tmp_path / "mathml-browser-e2e-data",
        CHAT2API_API_KEY="mathml-browser-e2e-master-key",
        CHAT2API_ADMIN_USERNAME="mathml-browser-e2e-admin",
        CHAT2API_ADMIN_PASSWORD="mathml-browser-e2e-admin-password",
        CHAT2API_PAIRING_CODE="mathml-browser-e2e-pairing-code",
        CHAT2API_PUBLIC_URL=base_url,
    ))
    install_control_plane_v1(app)
    shared_key, _shared_token = asyncio.run(app.state.api_keys.create("MathML browser E2E shared"))
    app.state.control_plane.update_client({"api_key_id": shared_key["key_id"]})
    install_user_console_v104_patch(app)
    install_web_chat_features_v1(app)

    server = uvicorn.Server(uvicorn.Config(
        app, host="127.0.0.1", port=port, log_level="error", lifespan="on",
    ))
    server_thread = threading.Thread(target=server.run, daemon=True)
    server_thread.start()
    try:
        ready = False
        for _ in range(120):
            if server.started:
                try:
                    with urlopen(base_url + "/chat", timeout=1) as response:
                        if response.status == 200:
                            ready = True
                            break
                except (OSError, URLError):
                    pass
            time.sleep(0.25)
        assert ready, "Web Chat MathML test server did not become ready"

        results: dict[str, dict[str, object]] = {}
        with sync_playwright() as playwright:
            for engine_name in ("chromium", "firefox", "webkit"):
                engine = getattr(playwright, engine_name)
                browser = engine.launch(
                    headless=True,
                    args=["--no-sandbox"] if engine_name == "chromium" else [],
                )
                context = browser.new_context()
                try:
                    email = f"mathml-{engine_name}-browser-e2e@example.test"
                    registered = context.request.post(
                        base_url + "/api/user/register",
                        headers={"Origin": base_url},
                        data={"email": email, "password": "mathml-browser-e2e-password"},
                    )
                    assert registered.status == 200, registered.text()

                    page = context.new_page()
                    page.set_viewport_size({"width": 1024, "height": 768})
                    page.goto(base_url + "/chat", wait_until="domcontentloaded")
                    page.wait_for_function(
                        "() => window.Chat2APINativeRendererV1 && window.katex "
                        "&& typeof window.katex.render === 'function'",
                        timeout=20000,
                    )
                    result = page.evaluate("""async () => {
                      await document.fonts.ready;
                      const host = document.createElement("div");
                      host.id = "mathml-browser-e2e-host";
                      host.style.width = "320px";
                      host.style.maxWidth = "100%";
                      host.style.fontSize = "16px";
                      host.style.color = "rgb(32, 32, 32)";
                      document.body.appendChild(host);
                      const snapshot = {
                        version: 1, revision: 1, finality: "verified-final",
                        assets: [], files: [],
                        root: {tag: "div", children: [
                          {tag: "math", math_attrs: {
                            display: "block", displaystyle: "true", scriptlevel: "0",
                            mathvariant: "normal"
                          }, children: [{tag: "semantics", children: [
                            {tag: "mrow", children: [
                              {tag: "mi", text: "x"},
                              {tag: "mo", text: "+"},
                              {tag: "mn", text: "1"}
                            ]},
                            {tag: "annotation", math_attrs: {encoding: "application/x-tex"}, text: "x+1"}
                          ]}]},
                          {tag: "math", math_attrs: {
                            display: "block", mathsize: "1.25em",
                            mathcolor: "#123456", mathbackground: "#fafafa", dir: "rtl"
                          }, children: [{tag: "semantics", children: [
                            {tag: "mfrac", math_attrs: {linethickness: "0.08em"}, children: [
                              {tag: "mi", text: "a"},
                              {tag: "mi", text: "b"}
                            ]},
                            {tag: "annotation", math_attrs: {encoding: "application/x-tex"}, text: "\\frac{a}{b}"}
                          ]}]},
                          {tag:"button",interaction_id:"nc_1_1",
                            control:{kind:"action",label:"Sources",disabled:false}}
                        ]}
                      };
                      const rendered = window.Chat2APINativeRendererV1.renderNativeSnapshot(
                        host, snapshot, [{
                          url:"https://docs.example.org/native-source",
                          title:"Native source documentation",
                          snippet:"Verified source link preview"
                        }], () => true
                      );
                      if (!rendered) throw new Error("native renderer rejected MathML snapshot");
                      const sourceTrigger=host.querySelector(".native-source-chip-trigger");
                      if(!sourceTrigger)throw new Error("grouped source trigger was not rendered");
                      sourceTrigger.focus();
                      const sourceLinks=document.querySelector(".native-source-chip-links");
                      if(!sourceLinks)throw new Error("body-level grouped source portal was not rendered");
                      const sourcePortalOutsideHost=!host.contains(sourceLinks)&&sourceLinks.parentElement===document.body;
                      const sourceExpandedOnFocus=sourceTrigger.getAttribute("aria-expanded")==="true";
                      const sourceControlsMatch=sourceTrigger.getAttribute("aria-controls")===sourceLinks.id;
                      const sourceVisibleOnFocus=getComputedStyle(sourceLinks).display==="grid";
                      const sourceLink=sourceLinks.querySelector("a.native-inline-reference");
                      const sourceLinkHref=sourceLink?.getAttribute("href") || "";
                      const sourceLinkUnderlined=Boolean(sourceLink)
                        && getComputedStyle(sourceLink).textDecorationLine.includes("underline");
                      sourceTrigger.dispatchEvent(new KeyboardEvent("keydown",{key:"Escape",bubbles:true}));
                      const sourceCollapsedOnEscape=sourceTrigger.getAttribute("aria-expanded")==="false";
                      const sourceHiddenOnEscape=getComputedStyle(sourceLinks).display==="none";
                      sourceTrigger.blur();
                      sourceTrigger.focus();
                      const sourceReopensOnFocus=sourceTrigger.getAttribute("aria-expanded")==="true"
                        && getComputedStyle(sourceLinks).display==="grid";
                      await document.fonts.ready;
                      const katex = host.querySelector(".native-katex .katex");
                      const katexBox = katex?.getBoundingClientRect();
                      const nativeMath = host.querySelector("math.native-mathml");
                      const nativeWrapper = nativeMath?.closest(".native-math-scroll");
                      const nativeBox = nativeMath?.getBoundingClientRect();
                      const nativeStyle = nativeMath ? getComputedStyle(nativeMath) : null;
                      return {
                        rendered,
                        sourceExpandedOnFocus,
                        sourceControlsMatch,
                        sourceVisibleOnFocus,
                        sourceLinkHref,
                        sourceLinkUnderlined,
                        sourceCollapsedOnEscape,
                        sourceHiddenOnEscape,
                        sourceReopensOnFocus,
                        sourcePortalOutsideHost,
                        katexPresent: Boolean(katex),
                        katexWidth: katexBox?.width || 0,
                        katexHeight: katexBox?.height || 0,
                        nativePresent: Boolean(nativeMath),
                        nativeWidth: nativeBox?.width || 0,
                        nativeHeight: nativeBox?.height || 0,
                        nativeFontSize: nativeStyle?.fontSize || "",
                        nativeColor: nativeStyle?.color || "",
                        nativeBackground: nativeStyle?.backgroundColor || "",
                        nativeDirection: nativeStyle?.direction || "",
                        nativeDisplay: nativeStyle?.display || "",
                        nativeMathsize: nativeMath?.getAttribute("mathsize") || "",
                        fractionLine: nativeMath?.querySelector("mfrac")?.getAttribute("linethickness") || "",
                        wrapperWidth: nativeWrapper?.clientWidth || 0,
                        wrapperScrollWidth: nativeWrapper?.scrollWidth || 0,
                        katexFontsReady: document.fonts.check("16px KaTeX_Main")
                      };
                    }""")
                    assert result["rendered"] is True
                    assert result["sourceExpandedOnFocus"] is True, f"{engine_name}: source popover did not expose expanded state"
                    assert result["sourceControlsMatch"] is True, f"{engine_name}: source trigger is not linked to its popover"
                    assert result["sourceVisibleOnFocus"] is True, f"{engine_name}: source links did not open on focus"
                    assert result["sourcePortalOutsideHost"] is True, f"{engine_name}: citation popover was not portaled to document.body"
                    assert result["sourceLinkHref"] == "https://docs.example.org/native-source"
                    assert result["sourceLinkUnderlined"] is True, f"{engine_name}: source hyperlink is not visibly underlined"
                    assert result["sourceCollapsedOnEscape"] is True, f"{engine_name}: Escape did not close source links"
                    assert result["sourceHiddenOnEscape"] is True, f"{engine_name}: Escape left source links visible"
                    assert result["sourceReopensOnFocus"] is True, f"{engine_name}: source links did not reopen on focus"
                    assert result["katexPresent"] is True, f"{engine_name}: TeX annotation did not use KaTeX"
                    assert result["nativePresent"] is True, f"{engine_name}: styled MathML did not stay native"
                    assert float(result["katexWidth"]) > 0 and float(result["katexHeight"]) > 0
                    assert float(result["nativeWidth"]) > 0 and float(result["nativeHeight"]) > 0
                    assert result["nativeFontSize"] == "20px", f"{engine_name}: mathsize was not normalized"
                    assert result["nativeColor"] == "rgb(18, 52, 86)"
                    assert result["nativeBackground"] == "rgb(250, 250, 250)"
                    assert result["nativeDirection"] == "rtl"
                    assert result["nativeDisplay"] == "block"
                    assert result["nativeMathsize"] == "1.25em"
                    assert result["fractionLine"] == "0.08em"
                    assert result["katexFontsReady"] is True, f"{engine_name}: vendored KaTeX fonts did not load"
                    assert int(result["wrapperWidth"]) <= 320
                    assert int(result["wrapperScrollWidth"]) >= int(result["wrapperWidth"])

                    image_bytes=base64.b64decode(
                        "iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAYAAABytg0kAAAAGElEQVR4nAXBAQEAAAjDIG7/zhMWKafAA0LzBf5cKv1OAAAAAElFTkSuQmCC"
                    )
                    page.route(
                        "**/api/media/media_123456/token_12345678",
                        lambda route: route.fulfill(status=200,content_type="image/png",body=image_bytes),
                    )
                    rendered_native_visual = page.evaluate("""() => {
                      const host=document.createElement("div");
                      host.id="native-rich-cross-engine";
                      host.style.cssText=[
                        "position:fixed","left:12px","top:12px","z-index:2147483647",
                        "width:760px","max-width:760px","max-height:80vh","overflow-y:auto","padding:16px",
                        "background:#fff","color:#202020","font:16px Arial,sans-serif",
                        "line-height:1.4","box-sizing:border-box"
                      ].join(";");
                      document.body.appendChild(host);
                      const snapshot={
                        version:1,revision:2,finality:"verified-final",
                        assets:[location.origin+"/api/media/media_123456/token_12345678"],
                        files:[],
                        root:{tag:"div",children:[
                          {tag:"h2",text:"原生富内容跨浏览器回归"},
                          {tag:"table",style:{width:"100%"},children:[
                            {tag:"tbody",children:[
                              {tag:"tr",children:[
                                {tag:"td",text:"商品名称"},
                                {tag:"td",text:"专业录音设备"},
                              ]},
                              {tag:"tr",children:[
                                {tag:"td",text:"价格"},
                                {tag:"td",text:"$129.00"},
                              ]},
                            ]},
                          ]},
                          {tag:"img",media_index:0,intrinsic_width:320,intrinsic_height:180},
                          {tag:"button",interaction_id:"nc_2_1",control:{
                            kind:"action",label:"下一步",disabled:false,
                          }},
                          {tag:"input",interaction_id:"nc_2_2",style:{width:"240px"},control:{
                            kind:"range",label:"强度",disabled:false,min:0,max:100,step:5,value:50,
                          }},
                          {tag:"select",interaction_id:"nc_2_3",style:{width:"240px"},control:{
                            kind:"select",label:"图表类型",disabled:false,selected:"line",
                          },children:[
                            {tag:"option",text:"折线图",control:{
                              kind:"option",value:"line",disabled:false,selected:true,
                            }},
                            {tag:"option",text:"柱状图",control:{
                              kind:"option",value:"bar",disabled:false,selected:false,
                            }},
                          ]},
                          {tag:"details",interaction_id:"nc_2_4",control:{
                            kind:"disclosure",open:true,
                          },children:[
                            {tag:"summary",text:"详细说明"},
                            {tag:"p",text:"保留原生折叠内容和状态。"},
                          ]},
                          {tag:"button",interaction_id:"nc_2_5",control:{
                            kind:"toggle",role:"disclosure",label:"选择账户",disabled:false,pressed:false,
                          }},
                          {tag:"div",style:{width:"240px"},control:{
                            kind:"listbox",label:"账户列表",disabled:false,group:"lb_1",
                          },children:[
                            {tag:"button",interaction_id:"nc_2_6",control:{
                              kind:"listbox_option",label:"Checking",disabled:false,selected:true,group:"lb_1",
                            }},
                            {tag:"button",interaction_id:"nc_2_7",control:{
                              kind:"listbox_option",label:"Savings",disabled:false,selected:false,group:"lb_1",
                            }},
                          ]},
                          {tag:"div",style:{width:"240px"},control:{
                            kind:"listbox",label:"筛选条件",disabled:false,group:"lb_2",multiselectable:true,
                          },children:[
                            {tag:"button",interaction_id:"nc_2_8",control:{
                              kind:"listbox_option",label:"已打开",disabled:false,selected:true,group:"lb_2",multiselectable:true,
                            }},
                            {tag:"button",interaction_id:"nc_2_9",control:{
                              kind:"listbox_option",label:"已分配",disabled:false,selected:true,group:"lb_2",multiselectable:true,
                            }},
                          ]},
                          {tag:"div",style:{width:"240px"},control:{
                            kind:"tree",label:"文件树",disabled:false,group:"tr_2",multiselectable:false,
                          },children:[
                            {tag:"button",interaction_id:"nc_2_10",control:{kind:"treeitem",label:"src",disabled:false,
                              selected:true,expanded:true,expandable:true,group:"tr_2",multiselectable:false,level:1,posinset:1,setsize:2}},
                            {tag:"button",interaction_id:"nc_2_11",control:{kind:"treeitem",label:"index.ts",disabled:false,
                              selected:false,expanded:false,expandable:false,group:"tr_2",multiselectable:false,level:2,posinset:1,setsize:1}},
                            {tag:"button",interaction_id:"nc_2_12",control:{kind:"treeitem",label:"README.md",disabled:false,
                              selected:false,expanded:false,expandable:false,group:"tr_2",multiselectable:false,level:1,posinset:2,setsize:2}},
                          ]},
                          {tag:"div",style:{width:"240px"},control:{
                            kind:"grid",label:"任务表",disabled:false,group:"gr_2",multiselectable:false,rowcount:2,colcount:2,
                          },children:[
                            {tag:"button",interaction_id:"nc_2_13",control:{kind:"gridcell",label:"Open",disabled:false,
                              selected:true,group:"gr_2",multiselectable:false,role:"gridcell",rowindex:1,colindex:1}},
                            {tag:"button",interaction_id:"nc_2_14",control:{kind:"gridcell",label:"Assigned",disabled:false,
                              selected:false,group:"gr_2",multiselectable:false,role:"gridcell",rowindex:1,colindex:2}},
                            {tag:"button",interaction_id:"nc_2_15",control:{kind:"gridcell",label:"Closed",disabled:false,
                              selected:false,group:"gr_2",multiselectable:false,role:"gridcell",rowindex:2,colindex:1}},
                          ]},
                          {tag:"div",style:{width:"320px"},control:{
                            kind:"treegrid",label:"项目任务",disabled:false,group:"tgr_2",
                            multiselectable:false,rowcount:2,colcount:2,
                          },children:[
                            {tag:"div",control:{kind:"treegridrow",group:"tgr_2",rowindex:1,level:1,
                              expanded:true,expandable:true,selected:true,disabled:false,colcount:2},children:[
                              {tag:"button",interaction_id:"nc_2_16",control:{kind:"treegridcell",label:"src",disabled:false,
                                selected:true,group:"tgr_2",multiselectable:false,role:"rowheader",rowindex:1,colindex:1}},
                              {tag:"button",interaction_id:"nc_2_17",control:{kind:"treegridcell",label:"Open",disabled:false,
                                selected:false,group:"tgr_2",multiselectable:false,role:"gridcell",rowindex:1,colindex:2}},
                            ]},
                            {tag:"div",control:{kind:"treegridrow",group:"tgr_2",rowindex:2,level:2,
                              expanded:false,expandable:false,selected:false,disabled:false,colcount:2},children:[
                              {tag:"button",interaction_id:"nc_2_18",control:{kind:"treegridcell",label:"index.ts",disabled:false,
                                selected:false,group:"tgr_2",multiselectable:false,role:"rowheader",rowindex:2,colindex:1}},
                              {tag:"button",interaction_id:"nc_2_19",control:{kind:"treegridcell",label:"Assigned",disabled:false,
                                selected:false,group:"tgr_2",multiselectable:false,role:"gridcell",rowindex:2,colindex:2}},
                            ]},
                          ]},
                        ]},
                      };
                      window.__nativeInteractionLog=[];
                      return window.Chat2APINativeRendererV1.renderNativeSnapshot(
                        host,snapshot,[],async payload=>{
                          window.__nativeInteractionLog.push({interaction_id:payload.interaction_id,action:payload.action,value:payload.value});
                          return {ok:true,persisted:true,revision:payload.revision+1};
                        },
                      );
                    }""")
                    assert rendered_native_visual is True, f"{engine_name}: native rich snapshot rejected"
                    page.locator("#native-rich-cross-engine .native-tree").focus()
                    page.keyboard.press("ArrowDown")
                    tree_focus=page.evaluate("() => document.activeElement?.getAttribute('aria-label')")
                    page.keyboard.press("Enter")
                    page.locator("#native-rich-cross-engine .native-grid").focus()
                    page.keyboard.press("ArrowDown")
                    page.keyboard.press("ArrowRight")
                    grid_focus=page.evaluate("() => document.activeElement?.getAttribute('aria-colindex')")
                    page.keyboard.press("Enter")
                    page.locator("#native-rich-cross-engine .native-treegrid").focus()
                    page.keyboard.press("ArrowDown")
                    page.keyboard.press("ArrowRight")
                    treegrid_child_level=page.evaluate("() => document.activeElement?.closest('.native-treegrid-row')?.getAttribute('aria-level')")
                    page.keyboard.press("ArrowLeft")
                    treegrid_parent_level=page.evaluate("() => document.activeElement?.closest('.native-treegrid-row')?.getAttribute('aria-level')")
                    page.keyboard.press("Enter")
                    page.wait_for_function("() => window.__nativeInteractionLog?.length === 3", timeout=10000)
                    interactions=page.evaluate("() => window.__nativeInteractionLog.map(item => [item.action,item.value])")
                    assert tree_focus == "src" and grid_focus == "2", f"{engine_name}: Tree/Grid keyboard focus navigation failed"
                    assert treegrid_child_level == "2" and treegrid_parent_level == "1", f"{engine_name}: TreeGrid hierarchical keyboard navigation failed"
                    assert interactions == [["activate",None],["activate",None],["activate",None]], f"{engine_name}: Tree/Grid/TreeGrid keyboard activation did not dispatch"

                    # The native renderer inserts a lazy image. Wait for the
                    # browser to load it before asking for a decoded frame.
                    page.wait_for_function("""() => {
                      const image = document.querySelector("#native-rich-cross-engine img");
                      return Boolean(image?.complete && image.naturalWidth > 0);
                    }""", timeout=10000)
                    native_visual = page.evaluate("""async () => {
                      const host = document.querySelector("#native-rich-cross-engine");
                      const image = host.querySelector("img");
                      await image.decode();
                      const box=selector=>{
                        const rect=host.querySelector(selector)?.getBoundingClientRect();
                        return rect?{width:rect.width,height:rect.height}:null;
                      };
                      const imageBox=box("img");
                      return {
                        table:box(".native-table-scroll"),
                        image:imageBox,
                        imageNaturalWidth:image.naturalWidth,
                        action:box(".native-action-control"),
                        range:box('input[type="range"]'),
                        select:box("select"),
                        disclosure:box("details"),
                        popupTrigger:box(".native-toggle-control[aria-expanded]"),
                        listbox:box(".native-listbox"),
                        listboxOption:box(".native-listbox-option"),
                        multiListbox:box(".native-listbox[aria-multiselectable='true']"),
                        multiListboxOption:box(".native-listbox[aria-multiselectable='true'] .native-listbox-option"),
                        tree:box(".native-tree"),
                        treeItem:box(".native-tree-item"),
                        grid:box(".native-grid"),
                        gridCell:box(".native-grid-cell"),
                        treegrid:box(".native-treegrid"),
                        treegridRow:box(".native-treegrid-row"),
                        treegridCell:box(".native-treegrid-cell"),
                        treegridRole:host.querySelector(".native-treegrid")?.getAttribute("role")||"",
                        treegridLevel:host.querySelector(".native-treegrid-row[aria-level='2']")?.getAttribute("aria-level")||"",
                        treegridRowCount:host.querySelectorAll(".native-treegrid-row").length,
                        treegridCellCount:host.querySelectorAll(".native-treegrid-cell").length,
                        treeRole:host.querySelector(".native-tree")?.getAttribute("role")||"",
                        treeLevel:host.querySelector(".native-tree-item[aria-level='2']")?.getAttribute("aria-level")||"",
                        gridRole:host.querySelector(".native-grid")?.getAttribute("role")||"",
                        gridRowIndex:host.querySelector(".native-grid-cell[aria-rowindex='2']")?.getAttribute("aria-rowindex")||"",
                        gridColIndex:host.querySelector(".native-grid-cell[aria-colindex='2']")?.getAttribute("aria-colindex")||"",
                        treeItemCount:host.querySelectorAll(".native-tree-item").length,
                        gridCellCount:host.querySelectorAll(".native-grid-cell").length,
                        multiSelectedOptionCount:host.querySelectorAll(".native-listbox[aria-multiselectable='true'] .native-listbox-option[aria-selected='true']").length,
                        popupTriggerExpanded:host.querySelector(".native-toggle-control[aria-expanded]")?.getAttribute("aria-expanded")||"",
                        listboxOptionCount:host.querySelectorAll(".native-listbox:not([aria-multiselectable='true']) .native-listbox-option").length,
                        selectedListboxOption:host.querySelector(".native-listbox:not([aria-multiselectable='true']) .native-listbox-option[aria-selected='true']")?.textContent||"",
                        rowCount:host.querySelectorAll("table tr").length,
                        optionCount:host.querySelectorAll("select option").length,
                      };
                    }""")
                    assert native_visual["imageNaturalWidth"] == 2
                    assert native_visual["rowCount"] == 2
                    assert native_visual["optionCount"] == 2
                    assert native_visual["popupTriggerExpanded"] == "false"
                    assert native_visual["listboxOptionCount"] == 2
                    assert native_visual["selectedListboxOption"] == "Checking"
                    assert native_visual["multiSelectedOptionCount"] == 2
                    assert native_visual["treeRole"] == "tree" and native_visual["treeLevel"] == "2"
                    assert native_visual["gridRole"] == "grid" and native_visual["gridRowIndex"] == "2" and native_visual["gridColIndex"] == "2"
                    assert native_visual["treeItemCount"] == 3 and native_visual["gridCellCount"] == 3
                    assert native_visual["treegridRole"] == "treegrid" and native_visual["treegridLevel"] == "2"
                    assert native_visual["treegridRowCount"] == 2 and native_visual["treegridCellCount"] == 4
                    for selector in ("table","image","action","range","select","disclosure",
                                     "popupTrigger","listbox","listboxOption","multiListbox","multiListboxOption",
                                     "tree","treeItem","grid","gridCell","treegrid","treegridRow","treegridCell"):
                        assert native_visual[selector] is not None
                        assert native_visual[selector]["width"] > 0
                        assert native_visual[selector]["height"] > 0
                    screenshot=page.locator("#native-rich-cross-engine").screenshot()
                    assert len(screenshot)>1000
                    results[engine_name] = {**result,"native_visual":native_visual}
                finally:
                    context.close()
                    browser.close()

        for metric in ("table","image","action","range","select","disclosure",
                       "popupTrigger","listbox","listboxOption","multiListbox","multiListboxOption",
                       "tree","treeItem","grid","gridCell","treegrid","treegridRow","treegridCell"):
            for dimension in ("width","height"):
                values=[float(results[name]["native_visual"][metric][dimension])
                        for name in ("chromium","firefox","webkit")]
                assert min(values)>0
                assert (max(values)-min(values))/max(values)<=0.20, (
                    f"Native {metric} {dimension} diverged across browser engines: {values}"
                )

        # KaTeX uses the same vendored font files and renderer in all engines.
        # Allow small platform font rasterization differences, but catch a
        # browser-specific fallback that materially changes formula geometry.
        for metric in ("katexWidth", "katexHeight"):
            values = [float(results[name][metric]) for name in ("chromium", "firefox", "webkit")]
            assert min(values) > 0
            assert (max(values) - min(values)) / max(values) <= 0.15, (
                f"KaTeX {metric} diverged across browser engines: {values}"
            )
    finally:
        server.should_exit = True
        server_thread.join(timeout=10)



def test_web_chat_long_rich_history_scroll_and_memory_across_browser_engines() -> None:
    metrics_by_engine={}
    with sync_playwright() as playwright:
        for engine_name in ("chromium","firefox","webkit"):
            engine=getattr(playwright,engine_name)
            browser=engine.launch(headless=True,args=["--no-sandbox"] if engine_name=="chromium" else [])
            page=browser.new_page(viewport={"width":1024,"height":768})
            try:
                page.set_content("""<!doctype html><html><head><meta charset="utf-8">
                  <style>
                    :root{--line:#d8d8d8;--link:#2463a6;--panel2:#f5f6f7;--accent:#3977c3}
                    body{margin:0;padding:12px;font:15px Arial,sans-serif;background:#fff;color:#202020}
                    #history{height:680px;overflow:auto;overflow-anchor:none;contain:layout paint style}
                    .chat-message{content-visibility:auto;contain-intrinsic-size:260px 220px;min-height:220px;
                      padding:12px 14px;border-bottom:1px solid #ddd;box-sizing:border-box}
                    .native-rich-root{display:block;max-width:100%;overflow-wrap:anywhere}
                    .native-rich-root table{border-collapse:collapse;width:100%;table-layout:fixed}
                    .native-rich-root td{border:1px solid #ddd;padding:4px}
                    .native-rich-root pre{white-space:pre-wrap;overflow-wrap:anywhere}
                    .native-rich-root a{color:var(--link);text-decoration:underline}
                  </style></head><body><main id="history"></main></body></html>""")
                metrics=page.evaluate("""async () => {
                  const history=document.getElementById("history");
                  const fragment=document.createDocumentFragment();
                  for(let index=0;index<1200;index++){
                    const article=document.createElement("article");
                    article.className="chat-message";
                    article.dataset.requestId="history-"+index;
                    const rich=document.createElement("div");rich.className="native-rich-root";
                    const heading=document.createElement("h3");heading.textContent="Rich reply "+index;
                    const paragraph=document.createElement("p");
                    paragraph.textContent=("A retained assistant reply with table, code, references and wrapping content. ").repeat(2);
                    const table=document.createElement("table");
                    const row=document.createElement("tr");
                    const first=document.createElement("td");first.textContent="row "+index;
                    const second=document.createElement("td");second.textContent="status "+(index%7);
                    row.append(first,second);table.append(row);
                    const pre=document.createElement("pre");const code=document.createElement("code");
                    code.textContent="const reply = "+index+";\\nreturn reply;";pre.append(code);
                    const link=document.createElement("a");link.href="#source-"+index;link.textContent="Source "+index;
                    rich.append(heading,paragraph,table,pre,link);article.append(rich);fragment.append(article);
                  }
                  history.append(fragment);
                  const first=history.firstElementChild,last=history.lastElementChild;
                  const nodeCount=history.querySelectorAll("*").length;
                  const start=performance.now();
                  for(let step=0;step<24;step++){
                    history.scrollTop=step%2?0:history.scrollHeight;
                    await new Promise(resolve=>requestAnimationFrame(resolve));
                  }
                  const scrollMs=performance.now()-start;
                  history.scrollTop=0;await new Promise(resolve=>requestAnimationFrame(resolve));
                  const firstHeight=first.getBoundingClientRect().height;
                  const firstText=first.textContent;
                  history.scrollTop=history.scrollHeight;await new Promise(resolve=>requestAnimationFrame(resolve));
                  const lastHeight=last.getBoundingClientRect().height;
                  const lastText=last.textContent;
                  return {
                    count:history.children.length,nodeCount,scrollHeight:history.scrollHeight,
                    scrollMs,firstHeight,lastHeight,firstText,lastText,
                    contentVisibility:getComputedStyle(first).contentVisibility,
                    heap:performance.memory?.usedJSHeapSize||null,
                  };
                }""")
                assert metrics["count"]==1200,f"{engine_name}: long history lost messages"
                assert metrics["nodeCount"]<18000,f"{engine_name}: rich history DOM node count exceeded its budget"
                assert metrics["scrollHeight"]>200000,f"{engine_name}: content-visibility did not preserve scroll geometry"
                assert metrics["scrollMs"]<5000,f"{engine_name}: repeated long-history scrolling stalled"
                assert "Rich reply 0" in metrics["firstText"] and "Source 0" in metrics["firstText"]
                assert "Rich reply 1199" in metrics["lastText"] and "Source 1199" in metrics["lastText"]
                assert metrics["contentVisibility"]=="auto",f"{engine_name}: offscreen rich replies must defer layout"
                if metrics["heap"] is not None:
                    assert metrics["heap"]<256*1024*1024,f"{engine_name}: browser heap exceeded 256 MiB"
                metrics_by_engine[engine_name]=metrics
            finally:
                page.close()
                browser.close()
    heights=[metrics_by_engine[name]["firstHeight"] for name in ("chromium","firefox","webkit")]
    assert max(heights)-min(heights)<=max(heights)*0.2,"long-history message layout diverged materially across engines"

