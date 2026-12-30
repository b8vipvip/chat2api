from __future__ import annotations

import asyncio
import socket
import threading
import time
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

import pytest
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
                            {tag: "annotation", math_attrs: {encoding: "application/x-tex"}, text: "\\\\frac{a}{b}"}
                          ]}]}
                        ]}
                      };
                      const rendered = window.Chat2APINativeRendererV1.renderNativeSnapshot(host, snapshot);
                      if (!rendered) throw new Error("native renderer rejected MathML snapshot");
                      const katex = host.querySelector(".native-katex .katex");
                      // A pre-render fonts.ready can already be resolved before WebKit
                      // discovers the fonts used by the new DOM during layout.
                      katex?.getBoundingClientRect();
                      const mainFaces = await document.fonts.load('16px "KaTeX_Main"', "1+")
                        .catch(() => []);
                      await document.fonts.ready;
                      const katexBox = katex?.getBoundingClientRect();
                      const nativeMath = host.querySelector("math.native-mathml");
                      const nativeWrapper = nativeMath?.closest(".native-math-scroll");
                      const nativeBox = nativeMath?.getBoundingClientRect();
                      const nativeStyle = nativeMath ? getComputedStyle(nativeMath) : null;
                      return {
                        rendered,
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
                        katexFontsReady: mainFaces.some(face => face.status === "loaded") &&
                          document.fonts.check('16px "KaTeX_Main"', "1+") &&
                          Boolean(katex && getComputedStyle(katex).fontFamily.includes("KaTeX_Main"))
                      };
                    }""")
                    assert result["rendered"] is True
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
                    results[engine_name] = result
                finally:
                    context.close()
                    browser.close()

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


@pytest.mark.parametrize("engine_name", ["chromium", "firefox", "webkit"])
def test_mode1_interrupted_preview_table_keyboard_and_replay(engine_name: str) -> None:
    """Use production browser scripts and a synthetic same-origin event journal."""
    assets = Path(__file__).resolve().parents[1] / "app"
    origin = "http://127.0.0.1:8765"
    requests: list[tuple[str, str]] = []
    with sync_playwright() as playwright:
        browser = getattr(playwright, engine_name).launch(
            headless=True, args=["--no-sandbox"] if engine_name == "chromium" else [],
        )
        try:
            page = browser.new_page(viewport={"width": 380, "height": 500})
            page.route(
                origin + "/fixture",
                lambda route: route.fulfill(
                    content_type="text/html",
                    body='<button id="before">Before</button><main id="host" style="width:260px"></main>',
                ),
            )

            def replay(route) -> None:
                requests.append((route.request.method, route.request.url))
                route.fulfill(
                    content_type="text/event-stream",
                    body=(
                        'id: 8\nevent: delivery.error\ndata: null\n\n'
                        'id: 9\nevent: delivery.stalled\ndata: {"partial_text":"preview only"}\n\n'
                    ),
                )

            page.route(origin + "/api/user/chat/requests/**", replay)
            page.goto(origin + "/fixture")
            page.add_style_tag(path=str(assets / "chat_client_v1.css"))
            page.add_script_tag(path=str(assets / "chat_native_renderer_v1.js"))
            page.add_script_tag(path=str(assets / "chat_stream_recovery_v1.js"))
            assert page.evaluate(
                """() => Chat2APINativeRendererV1.renderNativeSnapshot(
                 document.querySelector("#host"), {
                  version:1, revision:1, finality:"live-provisional", assets:[], files:[],
                  root:{tag:"div",children:[
                   {tag:"table",children:[{tag:"caption",text:"Synthetic table"},
                    {tag:"tbody",children:[{tag:"tr",children:Array.from({length:24},(_,i)=>
                      ({tag:"td",text:"column "+i}))}]}]},
                   {tag:"pre",children:[{tag:"code",text:"print(7)"}]}
                  ]}
                 }, [{url:"https://example.org/unverified-preview",title:"Unverified reference"}], null, {interruptedPreview:true})"""
            )
            assert "请求中断" in page.locator(".native-delivery-state").inner_text()
            assert "最终校验中" not in page.locator(".native-delivery-state").inner_text()
            assert page.locator("table caption").inner_text() == "Synthetic table"
            scroller = page.locator(".native-table-scroll")
            assert scroller.get_attribute("tabindex") == "0"
            assert scroller.evaluate("(el) => el.scrollWidth > el.clientWidth")
            page.locator("#before").focus()
            page.keyboard.press("Tab")
            assert scroller.evaluate("(el) => document.activeElement === el")
            page.keyboard.press("ArrowRight")
            page.wait_for_function("document.querySelector('.native-table-scroll').scrollLeft > 0")
            page.get_by_role("button", name="自动换行").click()
            assert page.locator("pre.native-code-wrap").count() == 1
            assert page.get_by_role("button", name="复制代码").count() == 0
            assert page.locator("#host a, #host img, #host video, #host audio, #host canvas").count() == 0

            result = page.evaluate(
                """async () => {
                 const seen=[];
                 const controller=window.Chat2APIStreamRecoveryV1.create({onEvent:e=>seen.push(e.id)});
                 const result=await controller.replay({
                  request_id:"req_fixture_v1",assistant_message_id:"message_fixture_v1"},7);
                 return {status:result.status,partial:result.partial_text,seen};
                }"""
            )
            assert result == {"status": "stalled", "partial": "preview only", "seen": [9]}
            assert requests == [("GET", origin + "/api/user/chat/requests/req_fixture_v1/events?after=7")]
        finally:
            browser.close()


@pytest.mark.parametrize("engine_name", ["chromium", "firefox", "webkit"])
def test_mode1_mixed_native_code_copy_preserves_explicit_line_breaks(engine_name: str) -> None:
    """Exercise the actual local renderer/copy button in three browser engines."""
    assets = Path(__file__).resolve().parents[1] / "app"
    origin = "http://127.0.0.1:8765"
    expected = "def greet():\n    return '你好'\n\ngreet()\n"
    snapshot = {
        "version": 1, "revision": 1, "finality": "verified-final", "assets": [], "files": [],
        "root": {"tag": "div", "children": [
            {"tag": "p", "text": "Before"},
            {"tag": "pre", "children": [{"tag": "code", "children": [
                {"tag": "span", "text": "def greet():"}, {"tag": "br"},
                {"tag": "span", "text": "    return '你好'"}, {"tag": "br"}, {"tag": "br"},
                {"tag": "span", "text": "greet()\n"},
            ]}]},
            {"tag": "table", "children": [{"tag": "tbody", "children": [
                {"tag": "tr", "children": [{"tag": "td", "text": "Table cell"}]},
            ]}]},
            {"tag": "p", "text": "After"},
        ]},
    }
    with sync_playwright() as playwright:
        browser = getattr(playwright, engine_name).launch(
            headless=True, args=["--no-sandbox"] if engine_name == "chromium" else [],
        )
        try:
            page = browser.new_page()
            page.route(origin + "/fixture", lambda route: route.fulfill(
                content_type="text/html", body='<main id="host"></main>',
            ))
            page.goto(origin + "/fixture")
            page.add_style_tag(path=str(assets / "chat_client_v1.css"))
            page.add_script_tag(path=str(assets / "chat_native_renderer_v1.js"))
            # Use a scoped clipboard sink instead of relying on host-machine
            # clipboard permissions. The real renderer and click handler run.
            page.evaluate("""() => Object.defineProperty(navigator, 'clipboard', {
                configurable:true, value:{writeText:async text=>{window.fixtureCopy=text;}}})""")
            assert page.evaluate("""snapshot => Chat2APINativeRendererV1.renderNativeSnapshot(
                document.querySelector('#host'),snapshot)""", snapshot)
            assert page.locator("pre code br").count() == 3
            assert page.locator("table td").inner_text() == "Table cell"
            page.get_by_role("button", name="复制代码").click()
            page.wait_for_function("typeof window.fixtureCopy === 'string'")
            assert page.evaluate("window.fixtureCopy") == expected
            # Inert interrupted recovery remains explicitly nonfinal and
            # never turns this local copy action on.
            interrupted = {**snapshot, "finality": "live-provisional", "interrupted_preview": True}
            assert page.evaluate("""snapshot => Chat2APINativeRendererV1.renderNativeSnapshot(
                document.querySelector('#host'),snapshot,[],null,{interruptedPreview:true})""", interrupted)
            assert page.locator("pre code br").count() == 3
            assert page.locator("table td").inner_text() == "Table cell"
            assert page.get_by_role("button", name="复制代码").count() == 0
            assert "未确认完整" in page.locator(".native-delivery-state").inner_text()
            assert page.evaluate("window.fixtureCopy") == expected
        finally:
            browser.close()


@pytest.mark.parametrize("engine_name", ["chromium", "firefox", "webkit"])
def test_mode1_interrupted_fallback_is_inert_before_native_hydration(engine_name: str) -> None:
    """Run the production renderMessages/presenters with a delayed synthetic recovery tree."""
    assets = Path(__file__).resolve().parents[1] / "app"
    source = (assets / "chat_client_v1.js").read_text(encoding="utf-8")
    start = source.index("  function appendTabInterruptedPreview(")
    end = source.index("  function syncSidebarNav(", start)
    component = source[start:end]
    origin = "http://127.0.0.1:8765"
    text = "partial marker\n\n```python\nx = 1\nprint(x)\n```\n\n[unconfirmed link](https://example.org/preview)"
    checkpoint = "493-U recovered original\n" + text
    projection = {
        "version": 1, "revision": 1, "finality": "live-provisional", "interrupted_preview": True,
        "assets": [], "files": [], "root": {"tag": "div", "children": [
            {"tag": "p", "text": "493-U recovered original"},
            {"tag": "table", "children": [{"tag": "tbody", "children": [
                {"tag": "tr", "children": [{"tag": "td", "text": "Table cell"}]},
            ]}]},
            {"tag": "pre", "children": [{"tag": "code", "text": "x = 1\nprint(x)"}]},
        ]},
    }
    with sync_playwright() as playwright:
        browser = getattr(playwright, engine_name).launch(
            headless=True, args=["--no-sandbox"] if engine_name == "chromium" else [],
        )
        try:
            page = browser.new_page()
            page.route(origin + "/fixture", lambda route: route.fulfill(
                content_type="text/html", body='<main id="chatScreen"><div id="messages"></div></main>',
            ))
            page.goto(origin + "/fixture")
            page.add_style_tag(path=str(assets / "chat_client_v1.css"))
            page.add_script_tag(path=str(assets / "chat_renderer_v2.js"))
            page.add_script_tag(path=str(assets / "chat_native_renderer_v1.js"))
            # Only unrelated shell/storage/network operations are fixture
            # stubs. The production message renderer and both presenters
            # execute on real browser DOM nodes. No external provider calls.
            page.evaluate("""({component,text,checkpoint}) => {
              const message={id:'fixture-message',role:'assistant',requestId:'req_fixture_493_U',
                pending:false,recoveryStatus:'error',content:text};
              const conversation={id:'fixture-conversation',messages:[message]};
              const state={storageKey:'fixture-owner',nativeSnapshots:new Map(),streaming:false};
              let snapshot=null;
              const $=id=>document.getElementById(id), currentConversation=()=>conversation;
              const shouldAutoScroll=()=>false,showOnly=()=>{},nativeSnapshotForMessage=()=>snapshot;
              const referencesForMessage=()=>[], nativePlaybackOptions=()=>null,recoveryStatusLabel=s=>s;
              const interruptedTextCache=(op,c,r)=>op==='read'&&c===conversation.id&&r===message.requestId?checkpoint:'';
              const createThinkingSummaryNode=()=>null,buildPluginResumeEvidence=()=>[],renderToolActivity=()=>{};
              const renderStandaloneMessageReferences=body=>{const a=document.createElement('a');a.href='https://example.org/source';a.textContent='Unconfirmed source';body.append(a);};
              const reconcileMessageArticles=(root,articles)=>root.replaceChildren(...articles);
              const ensureNativeSnapshotObserver=()=>null,observeNativeSnapshotArticle=()=>{},hydrateNativeSnapshotsNearViewport=()=>{};
              const bindNativeSnapshotScrollPruning=()=>{},pruneActiveNativeSnapshots=()=>false;
              const nativeSnapshotCanDeferLayout=()=>false,nativeSnapshotCanEvict=()=>false;
              const render=eval('(function(){'+component+'\\nreturn renderMessages;})()');
              window.fixtureHydrate=tree=>{snapshot=tree;render();};
              window.fixtureComplete=()=>{message.recoveryStatus='completed';snapshot=null;render();};
              render();
            }""", {"component": component, "text": text, "checkpoint": checkpoint})
            body = page.locator(".message-body")
            assert "未确认完整" in body.inner_text()
            assert text in body.text_content()
            assert checkpoint in body.text_content()
            assert body.locator("a, .code-copy, .native-code-copy").count() == 0
            assert page.get_by_role("button", name="复制", exact=True).count() == 0
            assert page.get_by_role("button", name="分享回复", exact=True).count() == 0
            assert page.get_by_role("button", name="重新生成此回复", exact=True).count() == 1
            # A separate browser task supplies the inert native tree only
            # after the pre-hydration assertions have completed.
            page.evaluate("tree=>window.fixtureHydrate(tree)", projection)
            assert body.locator("table td").inner_text() == "Table cell"
            assert body.locator("pre code").text_content() == "x = 1\nprint(x)"
            assert "未确认完整" in body.inner_text()
            assert body.locator("a, .code-copy, .native-code-copy").count() == 0
            assert page.get_by_role("button", name="复制", exact=True).count() == 0
            # An independently completed canonical text reply remains normal.
            page.evaluate("window.fixtureComplete()")
            assert body.locator(".code-copy").count() == 1
            assert page.get_by_role("button", name="复制", exact=True).count() == 1
            assert page.get_by_role("button", name="分享回复", exact=True).count() == 1
        finally:
            browser.close()
