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
from playwright.sync_api import expect, sync_playwright

from app.config import Settings
from app.main import create_app
from app.control_plane_v1_patch import install_control_plane_v1
from app.user_console_v104_patch import install_user_console_v104_patch
from app.web_chat_integration_v1 import install_web_chat_features_v1


def _free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


def test_web_chat_conversations_sync_between_two_browser_profiles(tmp_path: Path) -> None:
    port = _free_port()
    base_url = f"http://127.0.0.1:{port}"
    app = create_app(Settings(
        CHAT2API_DATA_DIR=tmp_path / "conversation-browser-e2e-data",
        CHAT2API_API_KEY="conversation-browser-e2e-master-key",
        CHAT2API_ADMIN_USERNAME="conversation-browser-e2e-admin",
        CHAT2API_ADMIN_PASSWORD="conversation-browser-e2e-admin-password",
        CHAT2API_PAIRING_CODE="conversation-browser-e2e-pairing-code",
        CHAT2API_PUBLIC_URL=base_url,
    ))
    install_control_plane_v1(app)
    shared_key, _shared_token = asyncio.run(app.state.api_keys.create("Web Chat conversation E2E shared"))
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
        assert ready, "Web Chat conversation test server did not become ready"

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, args=["--no-sandbox"])
            device_a = browser.new_context()
            device_b = browser.new_context()
            try:
                email = "conversation-sync-browser-e2e@example.org"
                password = "conversation-sync-browser-e2e-password"
                registered = device_a.request.post(
                    base_url + "/api/user/register",
                    headers={"Origin": base_url},
                    data={"email": email, "password": password},
                )
                assert registered.status == 200, registered.text()
                # No per-user API Key is created; both devices use the account
                # session and the server-configured shared Web Chat key.
                logged_in = device_b.request.post(
                    base_url + "/api/user/login",
                    headers={"Origin": base_url},
                    data={"email": email, "password": password},
                )
                assert logged_in.status == 200, logged_in.text()

                page_a = device_a.new_page()
                page_b = device_b.new_page()
                # Install the mock before page startup because the app may load
                # the plugin catalog during bootstrap, before the plus menu opens.
                page_a.route(
                    "**/api/user/plugins",
                    lambda route: route.fulfill(
                        status=200,
                        content_type="application/json",
                        body='{"data":[{"id":"github","name":"GitHub","enabled":true,"configured":true,"connected":true,"reauthorization_required":false}]}',
                    ),
                )
                page_a.goto(base_url + "/chat", wait_until="domcontentloaded")
                page_b.goto(base_url + "/chat", wait_until="domcontentloaded")
                for page in (page_a, page_b):
                    page.locator("#conversationList .muted-empty").wait_for(
                        state="visible", timeout=15000,
                    )
                assert device_a.request.get(base_url + "/api/user/keys").json()["data"] == []
                assert device_b.request.get(base_url + "/api/user/keys").json()["data"] == []

                # A short desktop viewport must keep both the account footer
                # and the composer/input inside the visible browser viewport.
                page_a.locator("#sidebarAccount").wait_for(state="visible", timeout=10000)
                page_a.set_viewport_size({"width": 1440, "height": 480})
                for selector in ("#sidebarAccount", "#composerArea", "#messageInput"):
                    element = page_a.locator(selector)
                    element.wait_for(state="visible", timeout=10000)
                    bounds = element.bounding_box()
                    assert bounds is not None, f"{selector} has no visible layout box"
                    assert bounds["y"] >= 0, f"{selector} starts above the viewport: {bounds}"
                    assert bounds["y"] + bounds["height"] <= 481, (
                        f"{selector} is clipped below a 480px viewport: {bounds}"
                    )
                # The plus menu must escape the footer's overflow-y:auto
                # scrollport; otherwise every menu row is clipped above it.
                page_a.locator("#composerPlusButton").click()
                tools_menu = page_a.locator("#composerToolsMenu")
                tools_menu.wait_for(state="visible", timeout=10000)
                assert tools_menu.evaluate("(element) => element.parentElement === document.body")
                assert tools_menu.locator("#composerAddImageMenuItem").is_visible()
                assert tools_menu.locator("#composerAddFileMenuItem").is_visible()
                github_item = page_a.get_by_role("menuitem", name="使用 GitHub")
                github_item.wait_for(state="visible", timeout=10000)
                menu_bounds = tools_menu.bounding_box()
                assert menu_bounds is not None
                assert menu_bounds["y"] >= 0, f"composer tools menu starts above viewport: {menu_bounds}"
                assert menu_bounds["y"] + menu_bounds["height"] <= 481, (
                    f"composer tools menu is clipped outside the short viewport: {menu_bounds}"
                )
                github_item.click()
                assert "@github" in page_a.locator("#messageInput").input_value()
                assert tools_menu.is_hidden()

                page_a.set_viewport_size({"width": 1280, "height": 720})

                # New Chat creates an in-memory draft only. Repeatedly opening
                # and abandoning drafts must not create durable server history.
                page_a.locator("#newChatButton").click()
                page_a.locator("#newChatButton").click()
                assert page_a.locator(".conversation-title").count() == 0
                page_a.wait_for_timeout(650)
                assert device_a.request.get(base_url + "/api/user/chat/conversations").json()["data"] == []
                page_a.reload(wait_until="domcontentloaded")
                page_a.locator("#conversationList .muted-empty").wait_for(
                    state="visible", timeout=15000,
                )
                assert page_a.locator("#conversationList .muted-empty").inner_text() == "还没有对话"
                assert page_a.locator(".conversation-title").count() == 0

                conversation_id = "conv_browser_sync_001"
                created_at = "2026-11-20T00:00:00Z"
                conversation_payload = {
                    "id": conversation_id,
                    "title": "Created on device A",
                    "model": "gpt-5.6-sol",
                    "apiKeyId": "",
                    "createdAt": created_at,
                    "updatedAt": created_at,
                    "messages": [
                        {
                            "id": "message_browser_sync_01",
                            "role": "user",
                            "content": "Cross-device sync message",
                            "createdAt": created_at,
                            "requestId": "",
                            "pending": False,
                            "recoveryStatus": "",
                        },
                        {
                            "id": "message_browser_tool_01",
                            "role": "assistant",
                            "content": "Sources: \uE200cite\uE202turn0search1\uE201 and \uE200cite\uE202turn0search0\uE201",
                            "createdAt": created_at,
                            "requestId": "",
                            "pending": False,
                            "recoveryStatus": "completed",
                            "references": [{
                                "id": "turn0search1",
                                "url": "https://docs.python.org/3/library/asyncio.html",
                                "title": "Python asyncio documentation",
                                "snippet": "Async I/O library documentation",
                            }],
                            "toolEvents": [{
                                "toolName": "browser.search",
                                "callId": "call-browser-search-01",
                                "resultId": "result-browser-search-01",
                                "status": "completed",
                                "arguments": '{"query":"cross-device sync"}',
                                "output": "Found two search results.",
                                "references": [
                                    {
                                        "id": "turn0search0",
                                        "url": "https://docs.python.org/3/library/",
                                        "title": "Python library reference",
                                        "snippet": "Official language documentation",
                                    },
                                    {"url": "javascript:" + "alert(1)", "title": "Unsafe reference"},
                                ],
                            }],
                        },
                    ],
                }
                # Exercise the real browser/server path with a history at the
                # new 500-message limit, not only a detached selector stress test.
                conversation_payload["messages"].extend([
                    {
                        "id": f"message_history_e2e_{index:04d}",
                        "role": "user" if index % 2 == 0 else "assistant",
                        "content": f"History {'message' if index % 2 == 0 else 'reply'} {index:04d}",
                        "createdAt": created_at,
                        "requestId": "",
                        "pending": False,
                        "recoveryStatus": "completed" if index % 2 else "",
                    }
                    for index in range(498)
                ])
                saved = page_a.evaluate(
                    """async ({conversationId, conversation}) => {
                      const response = await fetch(
                        "/api/user/chat/conversations/" + conversationId,
                        {
                          method: "PUT",
                          credentials: "same-origin",
                          headers: {"content-type": "application/json"},
                          body: JSON.stringify({expected_revision: 0, conversation})
                        }
                      );
                      return {status: response.status, body: await response.json()};
                    }""",
                    {"conversationId": conversation_id, "conversation": conversation_payload},
                )
                assert saved["status"] == 200, saved
                assert saved["body"]["conversation"]["revision"] == 1
                assert len(saved["body"]["conversation"]["messages"]) == 500

                page_b.reload(wait_until="domcontentloaded")
                synced_title = page_b.locator(".conversation-title").filter(
                    has_text="Created on device A"
                )
                synced_title.wait_for(state="visible", timeout=15000)
                assert synced_title.evaluate("(el) => el.tagName") == "A"
                # Initial history hydration can replace the sidebar anchor.
                # Retry against the live locator, not a detached element.
                expect(synced_title).to_have_css("text-decoration-line", "none", timeout=10000)
                href = synced_title.get_attribute("href")
                assert href and href.startswith("/chat?conversation=")
                # A native modifier-click opens an independent browser page.
                # Chromium headless emits the context page event, not always
                # the opener-associated popup event for a native link.
                with device_b.expect_page(timeout=10000) as linked_page_info:
                    synced_title.click(modifiers=["ControlOrMeta"])
                linked_page = linked_page_info.value
                try:
                    linked_page.get_by_text("Cross-device sync message").wait_for(state="visible", timeout=15000)
                    assert linked_page.url.endswith(href)
                finally:
                    linked_page.close()
                synced_title.click()
                page_b.get_by_text("Cross-device sync message").wait_for(
                    state="visible", timeout=10000,
                )
                page_b.get_by_text("History reply 0497").wait_for(state="visible", timeout=15000)
                assert page_b.locator(".message").count() == 500
                # The collapse control lives inside the sidebar and the
                # separate expand control remains reachable in the main area.
                expect(page_b.locator("#sidebar #sidebarCollapseButton")).to_be_visible()
                page_b.locator("#sidebarCollapseButton").click()
                expect(page_b.locator("#sidebar")).to_be_hidden()
                assert page_b.locator(".main-panel").bounding_box()["width"] > 500
                page_b.locator("#openSidebar").click()
                expect(page_b.locator("#sidebar")).to_be_visible()
                expect(page_b.locator("#conversationHeadingText")).to_have_text("Created on device A")
                page_b.locator("#conversationTitleButton").click()
                expect(page_b.locator("#conversationTitleMenu")).to_be_visible()
                expect(page_b.locator("[data-conversation-action]")).to_have_count(7)
                page_b.keyboard.press("Escape")
                expect(page_b.locator("#conversationTitleMenu")).to_be_hidden()
                page_b.locator("#chatScreen").evaluate("(el)=>el.scrollTo({top:0,behavior:'instant'})")
                expect(page_b.locator("#jumpToBottom")).to_be_visible()
                page_b.locator("#jumpToBottom").click()
                expect(page_b.locator("#jumpToBottom")).to_be_hidden()
                tool_summary = page_b.locator(".message-tool-event-status").filter(
                    has_text="browser · 插件调用 · 已完成"
                )
                tool_summary.wait_for(state="visible", timeout=10000)
                # Provider debug output and raw arguments are deliberately not
                # exposed in the conversation; only safe status and references remain.
                assert page_b.locator(".message-tool-event").count() == 0
                assert page_b.get_by_text("Found two search results.", exact=True).count() == 0
                citation_links = page_b.locator(".message-tool-reference")
                # One source comes from the final assistant annotation and one
                # from the completed browser.search tool result. Both must be
                # shown once, with the same numbering used by inline markers.
                assert citation_links.count() == 2
                assert citation_links.nth(0).get_attribute("href") == "https://docs.python.org/3/library/"
                assert citation_links.nth(0).inner_text().startswith("[2] Python library reference")
                assert citation_links.nth(1).get_attribute("href") == "https://docs.python.org/3/library/asyncio.html"
                assert citation_links.nth(1).inner_text().startswith("[1] Python asyncio documentation")
                inline_citations = page_b.locator(".inline-citation")
                assert inline_citations.count() == 2
                assert inline_citations.nth(0).get_attribute("href") == "https://docs.python.org/3/library/asyncio.html"
                assert inline_citations.nth(0).inner_text() == "[1]"
                assert inline_citations.nth(1).get_attribute("href") == "https://docs.python.org/3/library/"
                assert inline_citations.nth(1).inner_text() == "[2]"

                # Leave the app views before issuing the two explicit PUTs.
                # UI hydration can legitimately save normalized history while
                # rendering the 500 messages. Keep each browser profile and
                # its cached history, but isolate the compare-and-swap probes.
                for page in (page_a, page_b):
                    page.goto(base_url + "/healthz")
                baseline = device_a.request.get(base_url + "/api/user/chat/conversations")
                assert baseline.ok, baseline.text()
                base_revision = next(
                    item["revision"] for item in baseline.json()["data"]
                    if item["id"] == conversation_id
                )
                assert base_revision >= 1
                update_a = {**conversation_payload, "title": "Concurrent update from device A"}
                update_b = {**conversation_payload, "title": "Concurrent update from device B"}
                start_update = """({conversationId, conversation, expectedRevision}) => {
                  window.__pendingConversationUpdate = fetch(
                    "/api/user/chat/conversations/" + conversationId,
                    {
                      method: "PUT",
                      credentials: "same-origin",
                      headers: {"content-type": "application/json"},
                      body: JSON.stringify({expected_revision: expectedRevision, conversation})
                    }
                  ).then(async response => ({status: response.status, body: await response.json()}));
                  return true;
                }"""
                for page, payload in ((page_a, update_a), (page_b, update_b)):
                    page.evaluate(start_update, {
                        "conversationId": conversation_id,
                        "conversation": payload,
                        "expectedRevision": base_revision,
                    })
                concurrent_a = page_a.evaluate("() => window.__pendingConversationUpdate")
                concurrent_b = page_b.evaluate("() => window.__pendingConversationUpdate")
                assert sorted([concurrent_a["status"], concurrent_b["status"]]) == [200, 409], (
                    base_revision, concurrent_a["status"], concurrent_b["status"],
                    [result["body"].get("conversation", {}).get("revision")
                     for result in (concurrent_a, concurrent_b)],
                )
                conflict = concurrent_a if concurrent_a["status"] == 409 else concurrent_b
                assert conflict["body"]["conversation"]["revision"] == base_revision + 1
                saved_update = concurrent_a if concurrent_a["status"] == 200 else concurrent_b
                assert saved_update["body"]["conversation"]["revision"] == base_revision + 1
                winner = update_a if concurrent_a["status"] == 200 else update_b
                assert saved_update["body"]["conversation"]["title"] == winner["title"]
                assert conflict["body"]["conversation"]["title"] == winner["title"]

                latest_revision = page_a.evaluate(
                    """async (conversationId) => {
                      const response = await fetch("/api/user/chat/conversations", {
                        credentials: "same-origin"
                      });
                      if (!response.ok) throw new Error("conversation list request failed");
                      const body = await response.json();
                      const conversation = body.data.find(item => item.id === conversationId);
                      return conversation?.revision ?? null;
                    }""",
                    conversation_id,
                )
                assert latest_revision is not None
                assert latest_revision >= saved_update["body"]["conversation"]["revision"]

                deleted = page_a.evaluate(
                    """async ({conversationId, expectedRevision}) => {
                      const response = await fetch(
                        "/api/user/chat/conversations/" + conversationId +
                          "?expected_revision=" + encodeURIComponent(expectedRevision),
                        {method: "DELETE", credentials: "same-origin"}
                      );
                      return {status: response.status, body: await response.json()};
                    }""",
                    {
                        "conversationId": conversation_id,
                        "expectedRevision": latest_revision,
                    },
                )
                assert deleted["status"] == 200, deleted

                # Device B still has the old row in its local cache. The
                # server tombstone must win on refresh and prevent resurrection.
                page_b.goto(base_url + "/chat", wait_until="domcontentloaded")
                page_b.locator("#conversationList .muted-empty").wait_for(
                    state="visible", timeout=15000,
                )
                assert page_b.locator("#conversationList .muted-empty").inner_text() == "还没有对话"
                assert page_b.locator(".conversation-title").count() == 0
            finally:
                device_a.close()
                device_b.close()
                browser.close()
    finally:
        server.should_exit = True
        server_thread.join(timeout=10)


def test_web_chat_native_snapshot_adapts_to_client_theme() -> None:
    """Reproduce a light Worker snapshot inside a dark, then light, client."""
    root = Path(__file__).resolve().parents[1]
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=["--no-sandbox"])
        try:
            page = browser.new_page(viewport={"width": 390, "height": 800})
            page.set_content("""<html data-theme="dark"><body>
              <main class="main-panel"><div class="message assistant">
              <div class="message-body" id="reply"></div></div>
              <div class="composer"><textarea></textarea></div></main>
            </body></html>""")
            page.add_style_tag(path=str(root / "app" / "chat_client_v1.css"))
            page.add_script_tag(path=str(root / "app" / "chat_native_renderer_v1.js"))
            assert page.evaluate("""() => window.Chat2APINativeRendererV1.renderNativeSnapshot(
              document.querySelector('#reply'), {
                version:1, revision:1, finality:'verified-final', assets:[], files:[],
                root:{tag:'div',style:{color:'#111111',backgroundColor:'#ffffff',width:'1100px',marginLeft:'350px'},children:[
                  {tag:'p',text:'Native text',children:[
                    {tag:'span',text:'Native accent',style:{color:'#008000',colorSource:'authored',backgroundColor:'#e6f4ea',borderColor:'#b7dfc2',borderWidth:'1px',borderStyle:'solid'}}
                  ]},
                  {tag:'p',children:[{tag:'span',style:{display:'inline-flex',gap:'4px'},children:[
                    {tag:'span',style:{display:'flex',flexDirection:'column'},children:[
                      {tag:'div',style:{display:'flex',gap:'4px'},children:[
                        {tag:'span',style:{display:'flex'},children:[{tag:'span',text:'old.narit.or.th'}]},
                        {tag:'span',style:{display:'flex'},children:[{tag:'span',text:'+3'}]}
                      ]}
                    ]}
                  ]}]},
                  {tag:'div',style:{display:'flex',flexDirection:'column',width:'1558px',height:'295px',padding:'0 395px'},children:[
                    {tag:'div',style:{display:'block',width:'1558px',padding:'0 395px'},children:[
                      {tag:'table',style:{width:'768px',borderWidth:'3px',borderStyle:'solid'},children:[{tag:'tbody',children:[
                        {tag:'tr',children:[{tag:'th',text:'Heading',style:{backgroundColor:'#ffffff'}},
                          {tag:'th',text:'Content'}]},
                        ...Array.from({length:7},(_,i)=>({tag:'tr',style:{height:'37px',borderWidth:'3px',borderStyle:'solid'},children:[
                          {tag:'td',text:'Stage '+i,style:{whiteSpace:'nowrap',width:'220px'}},
                          {tag:'td',...(i===6?{style:{color:'#c00000',colorSource:'authored'}}:i===5?{style:{color:'#000000',colorSource:'authored'}}:{}),children:[{tag:'p',text:'Value '+i,style:{width:'548px',height:'20px'}}]}
                        ]}))
                      ]}]}
                    ]},
                    {tag:'div',style:{width:'1558px',height:'295px'}}
                  ]},
                  {tag:'p',text:'After table'}
                ]}
              }, [
                {url:'https://www.old.narit.or.th/',title:'NARIT',snippet:'Thai calendar source'},
                {url:'https://library.example.org/',title:'National library',snippet:'Calendar research'},
                {url:'https://research.example.org/',title:'Calendar research',snippet:'Regional study'},
                {url:'https://archive.example.org/',title:'Archive',snippet:'Historical calendar'}
              ])""")
            source_trigger = page.locator(".native-source-chip-trigger")
            assert source_trigger.count() == 1
            source_trigger.focus()
            assert source_trigger.get_attribute("aria-expanded") == "true"
            source_portal = page.locator(".native-source-chip-links")
            assert source_portal.count() == 1
            assert source_portal.evaluate("(el) => el.parentElement === document.body") is True
            for width in (390, 768, 1280):
                page.set_viewport_size({"width": width, "height": 800})
                for theme, text_color, page_color in (
                    ("dark", "rgb(236, 236, 236)", "rgb(33, 33, 33)"),
                    ("light", "rgb(37, 37, 37)", "rgb(255, 255, 255)"),
                ):
                    page.evaluate("(theme) => document.documentElement.dataset.theme = theme", theme)
                    assert page.locator(".native-rich-root p").first.evaluate("(el) => getComputedStyle(el).color") == text_color
                    assert page.locator(".native-inline-reference").count() == 4
                    assert page.locator(".native-inline-reference").nth(0).get_attribute("href") == "https://www.old.narit.or.th/"
                    assert page.locator(".native-inline-reference").nth(3).get_attribute("href") == "https://archive.example.org/"
                    assert page.locator(".native-inline-reference").first.evaluate("(el) => getComputedStyle(el).textDecorationLine") == "underline"
                    assert page.get_by_text("Native accent", exact=True).evaluate(
                        "(el) => getComputedStyle(el).color"
                    ) == "rgb(0, 128, 0)"
                    assert page.get_by_text("Native accent", exact=True).evaluate(
                        "(el) => getComputedStyle(el).backgroundColor"
                    ) == "rgb(230, 244, 234)"
                    assert page.get_by_text("Native accent", exact=True).evaluate(
                        "(el) => getComputedStyle(el).borderColor"
                    ) == "rgb(183, 223, 194)"
                    assert page.locator(".native-rich-root td").first.evaluate("(el) => getComputedStyle(el).color") == text_color
                    assert page.locator(".native-rich-root tr:last-child td:last-child").evaluate("(el) => getComputedStyle(el).color") == "rgb(192, 0, 0)"
                    assert page.locator(".native-rich-root tr:nth-child(7) td:last-child").evaluate("(el) => getComputedStyle(el).color") == "rgb(0, 0, 0)"
                    assert page.locator(".native-rich-root th").first.evaluate("(el) => getComputedStyle(el).backgroundColor") == "rgb(255, 255, 255)"
                    assert page.locator(".main-panel").evaluate("(el) => getComputedStyle(el).backgroundColor") == page_color
                    assert page.locator(".composer textarea").evaluate("(el) => getComputedStyle(el).color") == text_color
                    assert page.locator(".native-rich-root").evaluate("(el) => el.scrollWidth <= el.clientWidth + 1")
                    assert page.locator(".native-table-scroll").evaluate("(el) => el.scrollWidth <= el.clientWidth + 1")
                    assert page.locator(".native-rich-root tr").count() == 8
                    assert page.locator(".native-rich-root td").count() == 14
                    assert page.locator(".native-rich-root td").first.evaluate("(el) => getComputedStyle(el).borderLeftWidth") == "0px"
                    assert page.locator(".native-rich-root td").first.evaluate("(el) => getComputedStyle(el).borderBottomWidth") == "1px"
                    rects = page.evaluate("""() => {
                      const root=document.querySelector('.native-rich-root');
                      const table=root.querySelector('table').getBoundingClientRect();
                      const first=root.querySelector('p').getBoundingClientRect();
                      const after=[...root.querySelectorAll('p')].at(-1).getBoundingClientRect();
                      return {tableX:table.x,firstX:first.x,tableBottom:table.bottom,afterY:after.y,
                        tableRight:table.right,rootRight:root.getBoundingClientRect().right};
                    }""")
                    assert abs(rects["tableX"] - rects["firstX"]) <= 1
                    assert rects["tableRight"] <= rects["rootRight"] + 1
                    assert rects["afterY"] >= rects["tableBottom"]
        finally:
            browser.close()


def test_web_chat_reconcile_preserves_live_native_article_focus() -> None:
    source = (Path(__file__).resolve().parents[1] / "app" / "chat_client_v1.js").read_text()
    start = source.index("  function reconcileMessageArticles(")
    end = source.index("  function renderMessages(", start)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=["--no-sandbox"])
        try:
            page = browser.new_page()
            page.set_content("""<div id="messages"><article id="old">Old text</article>
              <article id="native"><input id="slider" type="range" value="30"></article>
              <article id="stream">Partial</article></div>""")
            page.add_script_tag(content=source[start:end])
            result = page.evaluate("""() => {
              Object.assign(window,{state:{nativeSnapshotObserver:null},
                Chat2APINativeRendererV1:{flushPlaybackWithin:()=>{}}});
              const root=document.querySelector('#messages');
              const native=document.querySelector('#native');
              const input=native.querySelector('input');
              input.value='75';
              input.focus();
              const before=document.createElement('article');
              before.textContent='Updated';
              const after=document.createElement('article');
              after.textContent='Final';
              reconcileMessageArticles(root,[before,native,after]);
              return {same:root.children[1]===native,focus:document.activeElement===input,
                value:input.value,children:root.children.length,oldRemoved:!document.querySelector('#old')};
            }""")
            assert result == {"same": True, "focus": True, "value": "75", "children": 3, "oldRemoved": True}
        finally:
            browser.close()


def test_web_chat_native_reply_has_no_outer_scroll_frame_and_cards_reflow() -> None:
    """Fixed Worker dimensions must not create nested reply scrollbars or overlap cards."""
    root = Path(__file__).resolve().parents[1]
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=["--no-sandbox"])
        try:
            page = browser.new_page(viewport={"width": 390, "height": 600})
            page.set_content("""<html data-theme="light"><body>
              <main class="main-panel" style="height:100%"><div class="chat-screen"><div class="messages">
                <article class="message assistant"><div class="message-content">
                  <div class="message-body" id="reply"></div>
                </div></article>
                <article class="message user"><div class="message-content">
                  <div class="message-body" id="next">Next message</div>
                </div></article>
              </div></div></main></body></html>""")
            page.add_style_tag(path=str(root / "app" / "chat_client_v1.css"))
            page.add_script_tag(path=str(root / "app" / "chat_native_renderer_v1.js"))
            assert page.evaluate("""() => window.Chat2APINativeRendererV1.renderNativeSnapshot(
              document.querySelector('#reply'), {
                version:1,revision:1,finality:'verified-final',assets:[],files:[],
                root:{tag:'div',style:{display:'flex',flexDirection:'row',width:'1558px',
                  height:'40px',maxHeight:'60px',padding:'80px',borderStyle:'solid',
                  borderWidth:'2px',borderRadius:'12px'},children:[
                  {tag:'p',text:'Before calendar'},
                  {tag:'div',style:{display:'grid',width:'768px',height:'180px',
                    gridTemplateColumns:'384px 384px',gap:'12px',borderStyle:'solid',
                    borderWidth:'1px',borderRadius:'12px',padding:'16px'},children:[
                    {tag:'div',style:{width:'384px',height:'24px'},children:[
                      {tag:'p',text:'Calendar details '.repeat(40)},
                      {tag:'p',text:'First cell end'}]},
                    {tag:'div',style:{width:'384px',height:'24px'},children:[
                      {tag:'p',text:'More calendar details '.repeat(25)},
                      {tag:'p',text:'Second cell end'}]}
                  ]},
                  {tag:'p',text:'After calendar'},
                  {tag:'pre',children:[{tag:'code',text:'const longLine = "'+'x'.repeat(200)+'";'}]}
                ]}
              })""")
            for width in (390, 768, 1280):
                page.set_viewport_size({"width": width, "height": 600})
                for theme in ("light", "dark"):
                    page.evaluate("(theme) => document.documentElement.dataset.theme = theme", theme)
                    result = page.evaluate("""() => {
                      const root=document.querySelector('.native-rich-root');
                      const envelope=root.firstElementChild;
                      const card=envelope.children[1];
                      const after=envelope.children[2];
                      const codeCard=envelope.children[3];
    const code=codeCard.querySelector?.("pre.native-code-pre") || codeCard;
                      const next=document.querySelector('#next');
                      const rect=el=>el.getBoundingClientRect();
                      return {
                        outerOverflow:[getComputedStyle(root).overflowX,getComputedStyle(root).overflowY],
                        envelopeBorder:getComputedStyle(envelope).borderTopWidth,
                        cardBorder:getComputedStyle(card).borderTopWidth,
                        fits:root.scrollWidth<=root.clientWidth+1,
                        cardFits:rect(card).right<=rect(root).right+1,
                        cellsFit:[...card.children].every(el=>rect(el).right<=rect(card).right+1),
                        belowCard:rect(after).top>=rect(card).bottom-1,
                        belowReply:rect(next).top>=rect(root).bottom-1,
                        codeScroll:code.scrollWidth>code.clientWidth,
                        codeOverflow:getComputedStyle(code).overflowX,
                        chatScroll:document.querySelector('.chat-screen').scrollHeight>
                          document.querySelector('.chat-screen').clientHeight,
                      };
                    }""")
                    assert result["outerOverflow"] == ["visible", "visible"]
                    assert result["envelopeBorder"] == "0px"
                    assert result["cardBorder"] == "1px"
                    assert result["fits"] and result["cardFits"] and result["cellsFit"], result
                    assert result["belowCard"] and result["belowReply"], result
                    assert result["codeScroll"] and result["codeOverflow"] == "auto"
                    assert result["chatScroll"], result
        finally:
            browser.close()

def test_static_native_history_defers_offscreen_layout_without_losing_content() -> None:
    root=Path(__file__).resolve().parents[1]
    with sync_playwright() as playwright:
        browser=playwright.chromium.launch(headless=True,args=["--no-sandbox"])
        try:
            page=browser.new_page(viewport={"width":900,"height":600})
            page.set_content('<div id="pane" style="height:480px;overflow:auto"></div>')
            page.add_style_tag(path=str(root/"app"/"chat_client_v1.css"))
            page.evaluate("""() => {
              const pane=document.querySelector('#pane');
              for(let i=0;i<50;i++){
                const article=document.createElement('article');
                article.className='message assistant native-layout-deferred';
                article.id='reply-'+i;
                const body=document.createElement('div');
                body.className='native-rich-root';
                body.textContent='Native reply '+i+' '+('content '.repeat(500));
                article.appendChild(body);
                pane.appendChild(article);
              }
            }""")
            assert page.locator(".native-rich-root").count()==50
            assert page.locator("#reply-0").evaluate("(el)=>getComputedStyle(el).contentVisibility")=="auto"
            last=page.locator("#reply-49")
            last.scroll_into_view_if_needed()
            assert last.is_visible()
            assert last.evaluate("el=>el.textContent").startswith("Native reply 49")
            assert last.evaluate("el=>el.getBoundingClientRect().height")>0
            assert page.locator("#reply-0").text_content().startswith("Native reply 0")
        finally:
            browser.close()


def test_web_chat_long_worker_reply_remains_complete_and_scrollable() -> None:
    root = Path(__file__).resolve().parents[1]
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=["--no-sandbox"])
        try:
            page = browser.new_page(viewport={"width": 960, "height": 700})
            page.set_content(
                '<main id="chatScreen" class="chat-screen" '
                'style="height:620px;width:900px;overflow:auto">'
                '<div id="messages" class="messages"></div></main>'
            )
            page.add_style_tag(path=str(root / "app" / "chat_client_v1.css"))
            page.evaluate("""() => {
              const article=document.createElement("article");
              article.id="long-worker-reply";
              article.className="message assistant long-text-layout-deferred";
              const content=document.createElement("div");
              content.className="message-content";
              const body=document.createElement("div");
              body.className="message-body";
              content.appendChild(body);
              article.appendChild(content);
              for(let i=0;i<5000;i++){
                const paragraph=document.createElement("p");
                paragraph.style.minWidth="0";
                paragraph.style.maxWidth="100%";
                paragraph.style.overflowWrap="anywhere";
                paragraph.style.wordBreak="break-word";
                paragraph.textContent="Worker reply "+i+" "+("content ".repeat(3));
                body.appendChild(paragraph);
              }
              document.querySelector("#messages").appendChild(article);
            }""")
            metrics = page.locator("#long-worker-reply").evaluate("""article => ({
              paragraphs:article.querySelectorAll("p").length,
              textLength:article.textContent.length,
              contentVisibility:getComputedStyle(article).contentVisibility,
              intrinsicSize:getComputedStyle(article).containIntrinsicBlockSize,
              horizontalOverflow:article.scrollWidth>article.clientWidth+1,
            })""")
            assert metrics["paragraphs"] == 5000
            assert 200_000 < metrics["textLength"] <= 256_000
            assert metrics["contentVisibility"] == "auto"
            assert "800px" in metrics["intrinsicSize"]
            assert not metrics["horizontalOverflow"], metrics
            last = page.locator("#long-worker-reply p").last
            last.scroll_into_view_if_needed()
            assert last.is_visible()
            assert page.locator("#chatScreen").evaluate(
                "node => node.scrollWidth <= node.clientWidth + 1"
            )
            assert last.inner_text().endswith("content content content")
            assert page.locator("#chatScreen").evaluate(
                "node => node.scrollHeight > node.clientHeight"
            )
        finally:
            browser.close()

def test_web_chat_native_images_reflow_and_keep_authored_crop() -> None:
    """Native image grids must not replay Worker viewport px as client image sizes."""
    root = Path(__file__).resolve().parents[1]
    png = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGP4////fwAJ+wP9KobjigAAAABJRU5ErkJggg=="
    )
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=["--no-sandbox"])
        try:
            page = browser.new_page(viewport={"width": 390, "height": 600})
            page.route(
                "http://chat2api.test/",
                lambda route: route.fulfill(
                    status=200, content_type="text/html",
                    body="""<!doctype html><html data-theme="light"><body>
                      <main class="main-panel"><div class="chat-screen"><div class="messages">
                        <article class="message assistant"><div class="message-content">
                          <div class="message-body" id="reply"></div>
                        </div></article>
                      </div></div></main></body></html>""",
                ),
            )
            page.route(
                "http://chat2api.test/api/media/**",
                lambda route: route.fulfill(status=200, content_type="image/png", body=png),
            )
            page.goto("http://chat2api.test/")
            page.add_style_tag(path=str(root / "app" / "chat_client_v1.css"))
            page.add_script_tag(path=str(root / "app" / "chat_native_renderer_v1.js"))
            assert page.evaluate("""() => window.Chat2APINativeRendererV1.renderNativeSnapshot(
              document.querySelector("#reply"), {
                version:1,revision:31,finality:"verified-final",
                assets:[
                  "/api/media/media_123456/token_12345678",
                  "/api/media/media_234567/token_23456789",
                  "/api/media/media_345678/token_34567890",
                  "/api/media/media_456789/token_45678901",
                  "/api/media/media_567890/token_56789012",
                  "/api/media/media_678901/token_67890123"
                ],
                files:[],
                root:{tag:"div",children:[{
                  tag:"div",
                  style:{display:"grid",width:"768px",
                    gridTemplateColumns:"250.65625px 250.671875px 250.671875px",
                    gridAutoFlow:"row dense",justifyItems:"stretch",gap:"8px"},
                  children:[
                    {tag:"img",media_index:0,intrinsic_width:1024,intrinsic_height:1024,
                      style:{display:"block",maxWidth:"250.65625px",
                        aspectRatio:"250.65625 / 201",objectFit:"cover",objectPosition:"50% 50%"}},
                    {tag:"img",media_index:1,intrinsic_width:1147,intrinsic_height:860,
                      style:{display:"block",maxWidth:"250.671875px",
                        aspectRatio:"250.671875 / 201",objectFit:"cover",objectPosition:"50% 50%"}},
                    {tag:"img",media_index:2,intrinsic_width:1024,intrinsic_height:1024,
                      style:{display:"block",maxWidth:"250.671875px",
                        aspectRatio:"250.671875 / 201",objectFit:"cover",objectPosition:"50% 50%"}}
                  ]
                },
                {tag:"p",style:{textAlign:"left"},children:[
                  {tag:"img",media_index:3,intrinsic_width:1024,intrinsic_height:1024,
                    style:{display:"block",maxWidth:"420px",aspectRatio:"420 / 300",
                      objectFit:"contain",objectPosition:"50% 50%"}}
                ]},
                {tag:"p",style:{textAlign:"center"},children:[
                  {tag:"img",media_index:4,intrinsic_width:1024,intrinsic_height:1024,
                    style:{display:"inline-block",maxWidth:"280px",aspectRatio:"280 / 369",
                      objectFit:"cover",objectPosition:"50% 50%"}}
                ]},
                {tag:"p",style:{textAlign:"left"},children:[
                  {tag:"img",media_index:5,intrinsic_width:1024,intrinsic_height:1024,
                    style:{display:"block",maxWidth:"280px",marginLeft:"auto",marginRight:"auto",
                      aspectRatio:"280 / 369",objectFit:"cover",objectPosition:"50% 50%"}}
                ]}]}
              })""")
            for width in (390, 768, 1280):
                page.set_viewport_size({"width": width, "height": 600})
                result = page.evaluate("""() => {
                  const root=document.querySelector(".native-rich-root");
                  const grid=root.querySelector(".native-layout-container");
                  const images=[...grid.querySelectorAll("img")];
                  const rects=images.map(image=>image.getBoundingClientRect());
                  const gridRect=grid.getBoundingClientRect();
                  const standalone=[...root.querySelectorAll("p")].map(parent=>({
                    parent:parent.getBoundingClientRect(),
                    image:parent.querySelector("img")?.getBoundingClientRect()
                  }));
                  return {
                    count:images.length,
                    sameRow:Math.max(...rects.map(rect=>rect.top))-Math.min(...rects.map(rect=>rect.top))<1,
                    ordered:rects[0].left<rects[1].left && rects[1].left<rects[2].left,
                    fits:root.scrollWidth<=root.clientWidth+1 && grid.scrollWidth<=grid.clientWidth+1,
                    inside:rects.every(rect=>rect.left>=gridRect.left-1 && rect.right<=gridRect.right+1),
                    widths:rects.map(rect=>rect.width),
                    heights:rects.map(rect=>rect.height),
                    inlineDimensions:images.map(image=>[image.style.width,image.style.height]),
                    crop:images.map(image=>[getComputedStyle(image).objectFit,getComputedStyle(image).objectPosition]),
                    standaloneWidths:standalone.map(item=>item.image?.width||0),
                    standaloneHeights:standalone.map(item=>item.image?.height||0),
                    leftAligned:Math.abs(standalone[0].image.left-standalone[0].parent.left)<1,
                    centerAligned:Math.abs((standalone[1].image.left+standalone[1].image.right)/2-
                      (standalone[1].parent.left+standalone[1].parent.right)/2)<1,
                    marginCentered:Math.abs((standalone[2].image.left+standalone[2].image.right)/2-
                      (standalone[2].parent.left+standalone[2].parent.right)/2)<1,
                  };
                }""")
                assert result["count"] == 3
                assert result["sameRow"] and result["ordered"], result
                assert result["fits"] and result["inside"], result
                assert all(value > 40 for value in result["widths"]), result
                assert all(value > 20 for value in result["heights"]), result
                assert result["inlineDimensions"] == [["",""],["",""],["",""]], result
                assert result["crop"] == [["cover","50% 50%"]]*3, result
                assert result["standaloneWidths"][0] <= 420.5, result
                assert result["standaloneWidths"][1] <= 280.5, result
                assert abs(result["standaloneWidths"][0] / result["standaloneHeights"][0] - 1.4) < 0.02, result
                assert abs(result["standaloneWidths"][1] / result["standaloneHeights"][1] - (280/369)) < 0.02, result
                assert result["leftAligned"] and result["centerAligned"] and result["marginCentered"], result
        finally:
            browser.close()

def test_server_update_pin_removal_only_posts_after_explicit_confirmation() -> None:
    root = Path(__file__).resolve().parents[1]
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=["--no-sandbox"])
        try:
            page = browser.new_page()
            page.set_content('<nav class="nav"></nav><main class="content"></main>')
            page.evaluate("""() => {
                window.show = async () => {};
                window.removals = [];
                window.api = async (path, opt) => {
                    if (path === "/api/admin/server-update/pins/remove") {
                        window.removals.push({method: opt.method, ...opt.body});
                        return {};
                    }
                    if (path === "/api/admin/server-update/status") return {status:"idle"};
                    return {
                        status:{status:"idle"}, updater:{installed:true},
                        pinned_releases: window.removals.length ? [] : [
                            {id:"pin-1",name:"测试定版",available:true,verified:true}
                        ],
                    };
                };
            }""")
            page.add_script_tag(path=str(root / "app" / "admin_server_update.js"))
            page.evaluate('() => window.show("updates")')
            remove = page.get_by_role("button", name="移除定版", exact=True)
            dialog = page.get_by_role("dialog", name="确认移除定版")
            remove.click()
            assert dialog.is_visible()
            assert "测试定版" in dialog.inner_text()
            assert page.evaluate("window.removals") == []
            dialog.get_by_role("button", name="取消", exact=True).click()
            dialog.wait_for(state="hidden")
            assert page.evaluate("window.removals") == []
            remove.click()
            page.keyboard.press("Escape")
            dialog.wait_for(state="hidden")
            assert page.evaluate("window.removals") == []
            remove.click()
            dialog.get_by_role("button", name="永久移除", exact=True).click()
            remove.wait_for(state="detached")
            assert page.evaluate("window.removals") == [
                {"method": "POST", "pin_id": "pin-1", "confirm": True}
            ]
        finally:
            browser.close()


def test_web_chat_logout_confirmation_and_theme_selection_persist_in_browser(tmp_path: Path) -> None:
    port = _free_port()
    base_url = f"http://127.0.0.1:{port}"
    app = create_app(Settings(
        CHAT2API_DATA_DIR=tmp_path / "logout-theme-browser-e2e-data",
        CHAT2API_API_KEY="logout-theme-browser-e2e-master-key",
        CHAT2API_ADMIN_USERNAME="logout-theme-browser-e2e-admin",
        CHAT2API_ADMIN_PASSWORD="logout-theme-browser-e2e-admin-password",
        CHAT2API_PAIRING_CODE="logout-theme-browser-e2e-pairing-code",
        CHAT2API_PUBLIC_URL=base_url,
    ))
    install_control_plane_v1(app)
    shared_key, _shared_token = asyncio.run(app.state.api_keys.create("Web Chat logout/theme E2E shared"))
    app.state.control_plane.update_client({
        "api_key_id": shared_key["key_id"],
        "guest_enabled": True,
    })
    install_user_console_v104_patch(app)
    install_web_chat_features_v1(app)
    app.state.user_accounts.register(
        "logout-theme-browser-e2e@example.org",
        "logout-theme-browser-e2e-password",
        "Theme Tester",
    )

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
        assert ready, "Web Chat logout/theme E2E server did not become ready"

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, args=["--no-sandbox"])
            context = browser.new_context(viewport={"width": 1280, "height": 900})
            try:
                logged_in = context.request.post(
                    base_url + "/api/user/login",
                    headers={"Origin": base_url},
                    data={
                        "email": "logout-theme-browser-e2e@example.org",
                        "password": "logout-theme-browser-e2e-password",
                    },
                )
                assert logged_in.status == 200, logged_in.text()

                page = context.new_page()
                page.goto(base_url + "/chat", wait_until="domcontentloaded")
                account_trigger = page.locator("#accountMenuTrigger")
                logout = page.locator("#accountMenu #accountLogoutButton")
                page.wait_for_function(
                    "() => document.getElementById('accountName')?.textContent === 'Theme Tester'",
                    timeout=15000,
                )
                assert account_trigger.get_attribute("aria-expanded") == "false"
                assert logout.is_hidden()
                account_trigger.click()
                logout.wait_for(state="visible")
                assert account_trigger.get_attribute("aria-expanded") == "true"
                assert page.locator("#guestAccountActions").is_hidden()
                assert page.locator("header.topbar #themeSelect").count() == 1
                assert page.locator("aside.sidebar #themeSelect").count() == 0

                page.locator("#themeSelect").select_option("ocean")
                page.wait_for_function(
                    "() => document.documentElement.dataset.theme === 'ocean' "
                    "&& localStorage.getItem('chat2api.webchat.theme') === 'ocean'",
                    timeout=5000,
                )
                page.reload(wait_until="domcontentloaded")
                page.wait_for_function(
                    "() => document.getElementById('accountName')?.textContent === 'Theme Tester'",
                    timeout=15000,
                )
                assert page.locator("#themeSelect").input_value() == "ocean"

                account_trigger.click()
                logout.click()
                dialog = page.locator("#webChatLogoutDialog")
                dialog.wait_for(state="visible", timeout=5000)
                assert dialog.evaluate("(node) => node.open") is True
                page.locator("#webChatLogoutCancel").click()
                page.wait_for_function(
                    "() => !document.querySelector('#webChatLogoutDialog').open",
                    timeout=5000,
                )
                assert context.request.get(base_url + "/api/user/me").status == 200
                if account_trigger.get_attribute("aria-expanded") == "false":
                    account_trigger.click()
                logout.click()
                page.locator("#webChatLogoutSubmit").click()
                page.locator("#guestAccountActions").wait_for(state="visible", timeout=15000)
                assert page.locator("#accountName").inner_text() == "游客"
                assert page.locator("#accountLogoutButton").is_hidden()
                assert page.locator("#themeSelect").input_value() == "ocean"
                assert page.evaluate(
                    "() => localStorage.getItem('chat2api.webchat.theme')"
                ) == "ocean"
            finally:
                context.close()
                browser.close()
    finally:
        server.should_exit = True
        server_thread.join(timeout=10)



def test_native_modal_dialog_portal_focus_and_cleanup_across_browser_engines() -> None:
    """The native dialog portal must preserve modal keyboard behavior in all engines."""
    root = Path(__file__).resolve().parents[1]
    renderer = root / "app" / "chat_native_renderer_v1.js"
    snapshot = {
        "version": 1,
        "revision": 61,
        "finality": "verified-final",
        "assets": [],
        "files": [],
        "root": {
            "tag": "div",
            "children": [
                {
                    "tag": "button",
                    "interaction_id": "nc_61_1",
                    "control": {
                        "kind": "toggle",
                        "label": "More actions",
                        "disabled": False,
                        "pressed": True,
                        "role": "disclosure",
                        "popup_kind": "dialog",
                    },
                },
                {
                    "tag": "div",
                    "control": {
                        "kind": "dialog",
                        "label": "Export options",
                        "modal": True,
                        "open": True,
                        "source_id": "portal-export-dialog",
                        "trigger_interaction_id": "nc_61_1",
                    },
                    "children": [
                        {
                            "tag": "div",
                            "children": [
                                {
                                    "tag": "button",
                                    "interaction_id": "nc_61_2",
                                    "control": {
                                        "kind": "action",
                                        "label": "Confirm export",
                                        "disabled": False,
                                    },
                                },
                            ],
                        },
                        {
                            "tag": "button",
                            "interaction_id": "nc_61_3",
                            "control": {
                                "kind": "action",
                                "label": "Cancel export",
                                "disabled": False,
                            },
                        },
                    ],
                },
            ],
        },
    }

    with sync_playwright() as playwright:
        for browser_type in (playwright.chromium, playwright.firefox, playwright.webkit):
            browser = browser_type.launch(
                headless=True,
                args=["--no-sandbox"] if browser_type.name == "chromium" else [],
            )
            try:
                page = browser.new_page()
                page.set_content("<!doctype html><html><head></head><body><main><div id='native-host'></div></main></body></html>")
                page.add_script_tag(path=str(renderer))
                result = page.evaluate(
                    """async (snapshot) => {
                      const renderer=window.Chat2APINativeRendererV1;
                      const host=document.querySelector('#native-host');
                      const calls=[];
                      const onInteraction=payload=>{
                        calls.push(payload);
                        return Promise.resolve({
                          ok:true,revision:payload.revision+1,persisted:true,
                        });
                      };
                      const rendered=renderer.renderNativeSnapshot(host,snapshot,[],onInteraction);
                      const trigger=host.querySelector('.native-toggle-control');
                      const overlay=document.querySelector('.native-dialog-portal-overlay');
                      const dialog=document.querySelector('.native-dialog-portal');
                      const overlayInitiallyInBody=overlay.parentElement===document.body;
                      const overlayParentTagAtMount=overlay.parentElement?.tagName || null;
                      const bodyPresentAtMount=Boolean(document.body);
                      const hiddenDisplay=document.createElement('button');
                      hiddenDisplay.style.display='none';
                      dialog.appendChild(hiddenDisplay);
                      const hiddenVisibility=document.createElement('button');
                      hiddenVisibility.style.visibility='hidden';
                      dialog.appendChild(hiddenVisibility);
                      const inertContainer=document.createElement('div');
                      inertContainer.setAttribute('inert','');
                      const inertButton=document.createElement('button');
                      inertContainer.appendChild(inertButton);
                      dialog.appendChild(inertContainer);
                      const negativeTabIndex=document.createElement('button');
                      negativeTabIndex.setAttribute('tabindex','-1');
                      dialog.appendChild(negativeTabIndex);
                      const hiddenContainer=document.createElement('div');
                      hiddenContainer.style.display='none';
                      hiddenContainer.appendChild(document.createElement('button'));
                      dialog.appendChild(hiddenContainer);
                      const disabledFieldset=document.createElement('fieldset');
                      disabledFieldset.disabled=true;
                      disabledFieldset.appendChild(document.createElement('button'));
                      dialog.appendChild(disabledFieldset);
                      const actions=[...document.querySelectorAll('.native-dialog-portal .native-action-control')];
                      const focusInitially=actions.length===2 && document.activeElement===actions[0];
                      actions[1].focus();
                      const forward=new KeyboardEvent('keydown',{key:'Tab',bubbles:true,cancelable:true});
                      actions[1].dispatchEvent(forward);
                      const tabTrapped=forward.defaultPrevented && document.activeElement===actions[0];
                      const reverse=new KeyboardEvent('keydown',{key:'Tab',shiftKey:true,bubbles:true,cancelable:true});
                      actions[0].dispatchEvent(reverse);
                      const shiftTabTrapped=reverse.defaultPrevented && document.activeElement===actions[1];
                      const escape=new KeyboardEvent('keydown',{key:'Escape',bubbles:true,cancelable:true});
                      actions[1].dispatchEvent(escape);
                      const escapeClosed=escape.defaultPrevented && calls.length===1 &&
                        calls[0].interaction_id==='nc_61_1' &&
                        calls[0].action==='set_pressed' && calls[0].value===false;
                      const closed=JSON.parse(JSON.stringify(snapshot));
                      closed.revision=62;
                      closed.root.children[0].interaction_id='nc_62_1';
                      closed.root.children[0].control.pressed=false;
                      closed.root.children[1].control.open=false;
                      closed.root.children[1].control.trigger_interaction_id='nc_62_1';
                      const closedRendered=renderer.renderNativeSnapshot(host,closed,[],onInteraction);
                      const closedOverlay=document.querySelector('.native-dialog-portal-overlay');
                      const closedDialog=document.querySelector('.native-dialog-portal');
                      const restoredFocus=document.activeElement===host.querySelector('.native-toggle-control');
                      const oldPortalRemoved=!overlay.isConnected;
                      const closedHidden=closedRendered && closedOverlay.hidden && closedDialog.hidden;

                      const reopened=JSON.parse(JSON.stringify(snapshot));
                      reopened.revision=63;
                      reopened.root.children[0].interaction_id='nc_63_1';
                      reopened.root.children[1].control.trigger_interaction_id='nc_63_1';
                      const reopenedOk=renderer.renderNativeSnapshot(host,reopened,[],onInteraction);
                      const backdrop=document.querySelector('.native-dialog-portal-overlay');
                      backdrop.dispatchEvent(new MouseEvent('click',{bubbles:true}));
                      const backdropClosed=calls.length===2 &&
                        calls[1].interaction_id==='nc_63_1' &&
                        calls[1].action==='set_pressed' && calls[1].value===false;
                      const backdropFocus=document.activeElement===host.querySelector('.native-toggle-control');
                      // Removing a snapshot placeholder without rerendering the
                      // still-mounted host must invalidate and prune the body portal.
                      host.querySelector('.native-dialog-portal-placeholder').remove();
                      const staleEscape=new KeyboardEvent('keydown',{key:'Escape',bubbles:true,cancelable:true});
                      backdrop.firstElementChild.dispatchEvent(staleEscape);
                      backdrop.dispatchEvent(new MouseEvent('click',{bubbles:true}));
                      const orphanEventsIgnored=!staleEscape.defaultPrevented && calls.length===2;
                      await Promise.resolve(); // browser MutationObserver delivery
                      const orphanPruned=host.isConnected && !backdrop.isConnected;

                      // The same open source may be redrawn on snapshot arrival.
                      const focusOnlyActions=()=>[...document.querySelectorAll(
                        '.native-dialog-portal .native-action-control')];
                      const focusFixtureReady=renderer.renderNativeSnapshot(host,snapshot,[],onInteraction);
                      const beforeRefresh=focusOnlyActions()[1];
                      beforeRefresh.focus();
                      const focusEntered=document.activeElement===beforeRefresh;
                      await Promise.resolve();
                      const refreshRendered=renderer.renderNativeSnapshot(host,snapshot,[],onInteraction);
                      const afterRefresh=focusOnlyActions()[1];
                      const focusRetained=refreshRendered && !beforeRefresh.isConnected &&
                        document.activeElement===afterRefresh;

                      const outside=document.createElement('button');
                      outside.textContent='Outside the refreshed dialog';
                      document.body.appendChild(outside);
                      outside.focus();
                      const externalFocusEntered=document.activeElement===outside;
                      await Promise.resolve();
                      const externalRefresh=renderer.renderNativeSnapshot(host,snapshot,[],onInteraction);
                      const externalFocusRetained=externalRefresh && document.activeElement===outside;
                      // Run removal and closed refresh in the same microtask, before the observer can prune.
                      const preCloseOverlay=document.querySelector('.native-dialog-portal-overlay');
                      const preCloseMarker=host.querySelector('.native-dialog-portal-placeholder');
                      preCloseMarker.remove();
                      const orphanStillMounted=preCloseOverlay.isConnected &&
                        document.activeElement===outside;
                      const orphanClosedRendered=renderer.renderNativeSnapshot(host,closed,[],onInteraction);
                      const orphanClosedFocusRetained=orphanClosedRendered &&
                        document.activeElement===outside && !preCloseOverlay.isConnected &&
                        document.querySelector('.native-dialog-portal-overlay')?.hidden===true &&
                        calls.length===2;
                      // The stale action remains physically mounted until the observer runs.
                      const otherHost=document.createElement('div');
                      document.body.appendChild(otherHost);
                      const childCalls=[];
                      let acknowledge;
                      const ownerReady=renderer.renderNativeSnapshot(host,snapshot,[],payload=>{
                        childCalls.push(payload);
                        return new Promise(resolve=>{acknowledge=resolve;});
                      });
                      const orphanPortal=[...document.querySelectorAll('.native-dialog-portal-overlay')].at(-1);
                      const ownerActions=orphanPortal.querySelectorAll('.native-action-control');
                      ownerActions[0].click();
                      const submittedBeforeOrphan=ownerReady && childCalls.length===1 && !!acknowledge;
                      const siblingReady=renderer.renderNativeSnapshot(otherHost,snapshot,[],payload=>{
                        childCalls.push(payload);
                        return {ok:true};
                      });
                      const siblingPortal=[...document.querySelectorAll('.native-dialog-portal-overlay')].at(-1);
                      host.querySelector('.native-dialog-portal-placeholder').remove();
                      ownerActions[1].click();
                      const orphanActionIgnored=orphanPortal.isConnected && childCalls.length===1;
                      siblingPortal.querySelector('.native-action-control').click();
                      const siblingActionWorked=siblingReady && childCalls.length===2 &&
                        childCalls[1].action==='activate';
                      acknowledge?.({ok:true,persisted:false});
                      await Promise.resolve();
                      const orphanAckIgnored=!ownerActions[0].hasAttribute('title') &&
                        !orphanPortal.isConnected && siblingPortal.isConnected;
                      return {
                        rendered,overlayInBody:overlayInitiallyInBody,
                        overlayParentTag:overlayParentTagAtMount,bodyPresent:bodyPresentAtMount,
                        triggerControls:trigger.getAttribute('aria-controls')===dialog.id,
                        focusInitially,tabTrapped,shiftTabTrapped,escapeClosed,
                        closedRendered,restoredFocus,oldPortalRemoved,closedHidden,
                        reopenedOk,backdropClosed,backdropFocus,orphanEventsIgnored,orphanPruned,
                        focusFixtureReady,focusEntered,focusRetained,externalFocusEntered,externalFocusRetained,
                        orphanStillMounted,orphanClosedFocusRetained,
                        submittedBeforeOrphan,orphanActionIgnored,siblingActionWorked,orphanAckIgnored,
                      };
                    }""",
                    snapshot,
                )
                assert result["rendered"] is True, browser_type.name
                assert result["overlayInBody"] is True, f"{browser_type.name}: initial parent={result['overlayParentTag']}, body={result['bodyPresent']}"
                assert result["triggerControls"] is True, browser_type.name
                assert result["focusInitially"] is True, browser_type.name
                assert result["tabTrapped"] is True, browser_type.name
                assert result["shiftTabTrapped"] is True, browser_type.name
                assert result["escapeClosed"] is True, browser_type.name
                assert result["closedRendered"] is True, browser_type.name
                assert result["restoredFocus"] is True, browser_type.name
                assert result["oldPortalRemoved"] is True, browser_type.name
                assert result["closedHidden"] is True, browser_type.name
                assert result["reopenedOk"] is True, browser_type.name
                assert result["backdropClosed"] is True, browser_type.name
                assert result["backdropFocus"] is True, browser_type.name
                assert result["orphanEventsIgnored"] is True, browser_type.name
                assert result["orphanPruned"] is True, browser_type.name
                assert result["focusFixtureReady"] is True, browser_type.name
                assert result["focusEntered"] is True, browser_type.name
                assert result["focusRetained"] is True, browser_type.name
                assert result["externalFocusEntered"] is True, browser_type.name
                assert result["externalFocusRetained"] is True, browser_type.name
                assert result["orphanStillMounted"] is True, browser_type.name
                assert result["orphanClosedFocusRetained"] is True, browser_type.name
                assert result["submittedBeforeOrphan"] is True, browser_type.name
                assert result["orphanActionIgnored"] is True, browser_type.name
                assert result["siblingActionWorked"] is True, browser_type.name
                assert result["orphanAckIgnored"] is True, browser_type.name
            finally:
                browser.close()


def test_native_source_chip_renders_all_32_reference_cards_across_browser_engines() -> None:
    root = Path(__file__).resolve().parents[1]
    renderer = root / "app" / "chat_native_renderer_v1.js"
    snapshot = {
        "version": 1,
        "revision": 81,
        "finality": "verified-final",
        "assets": [],
        "files": [],
        "root": {
            "tag": "div",
            "children": [{
                "tag": "button",
                "interaction_id": "nc_81_1",
                "control": {
                    "kind": "action",
                    "label": "Sources+31",
                    "disabled": False,
                },
            }],
        },
    }
    long_host = "a" * 61 + ".example.org"
    references = [{
        "id": f"turnSource{index}",
        "url": f"https://{long_host}/reference/0" if index == 0 else f"https://source-{index:02d}.example.org/reference/{index}",
        # An exact title collision must not turn a counted Sources+31 group
        # into a slice starting at that later reference.
        "title": "T" * 112 if index == 0 else "Sources" if index == 1 else f"Source {index + 1}",
        "snippet": "S" * 176 if index == 0 else f"Description for source {index + 1}",
    } for index in range(32)]

    with sync_playwright() as playwright:
        for browser_type in (playwright.chromium, playwright.firefox, playwright.webkit):
            browser = browser_type.launch(
                headless=True,
                args=["--no-sandbox"] if browser_type.name == "chromium" else [],
            )
            try:
                page = browser.new_page()
                page.set_content("<main><div id='native-host'></div></main>")
                page.add_style_tag(path=str(root / "app" / "chat_client_v1.css"))
                page.add_script_tag(path=str(renderer))
                result = page.evaluate(
                    """({snapshot,references}) => {
                      const renderer=window.Chat2APINativeRendererV1;
                      const host=document.querySelector('#native-host');
                      const rendered=renderer.renderNativeSnapshot(host,snapshot,references);
                      const wrapper=host.querySelector('.native-source-chip-with-links');
                      const trigger=host.querySelector('.native-source-chip-trigger');
                      const openPopover=()=>{
                        trigger.click();
                        const popover=document.querySelector('.native-source-chip-links');
                        const links=[...document.querySelectorAll('.native-inline-reference')];
                        return {
                          expanded:trigger.getAttribute('aria-expanded'),
                          open:popover?.getAttribute('data-open'),
                          portalInBody:popover?.parentElement===document.body,
                          count:links.length,
                          urls:links.map(link=>link.href),
                          firstHref:links[0]?.href,
                          lastHref:links[31]?.href,
                          firstTitle:links[0]?.querySelector('strong')?.textContent,
                          firstSnippet:links[0]?.querySelector('span')?.textContent,
                          safeLink:links[0]?.target==='_blank' &&
                            links[0]?.rel.includes('noopener') &&
                            links[0]?.rel.includes('noreferrer') &&
                            links[0]?.referrerPolicy==='no-referrer',
                        };
                      };
                      const opened=openPopover();
                      trigger.click();
                      return {
                        rendered,
                        wrapper:!!wrapper,
                        trigger:!!trigger,
                        opened,
                        closed:trigger.getAttribute('aria-expanded')==='false' &&
                          document.querySelector('.native-source-chip-links')?.getAttribute('data-open')==='false',
                      };
                    }""",
                    {"snapshot": snapshot, "references": references},
                )
                assert result["rendered"] is True, browser_type.name
                assert result["wrapper"] is True, browser_type.name
                assert result["trigger"] is True, browser_type.name
                assert result["opened"]["expanded"] == "true", browser_type.name
                assert result["opened"]["open"] == "true", browser_type.name
                assert result["opened"]["portalInBody"] is True, browser_type.name
                assert result["opened"]["count"] == 32, browser_type.name
                assert result["opened"]["urls"] == [item["url"] for item in references], browser_type.name
                assert result["opened"]["firstHref"] == references[0]["url"], browser_type.name
                assert result["opened"]["lastHref"] == references[-1]["url"], browser_type.name
                assert result["opened"]["firstTitle"] == references[0]["title"], browser_type.name
                assert result["opened"]["firstSnippet"] == references[0]["snippet"], browser_type.name
                assert result["opened"]["safeLink"] is True, browser_type.name
                assert result["closed"] is True, browser_type.name
                page.locator(".native-source-chip-trigger").click()
                portal = page.locator(".native-source-chip-links")
                expect(portal).to_be_visible()
                for width, height, cap in ((900, 800, 360), (320, 480, 240), (320, 800, 300), (900, 800, 360)):
                    page.set_viewport_size({"width": width, "height": height})
                    expect(portal, f"{browser_type.name}: {width}x{height} max height").to_have_css(
                        "max-height", f"{cap}px"
                    )
                    layout = portal.evaluate("""el => {
                      const box = el.getBoundingClientRect();
                      return {height: box.height, top: box.top, bottom: box.bottom,
                              hasOverflow: el.scrollHeight > el.clientHeight};
                    }""")
                    assert cap - 1 <= layout["height"] <= cap, (browser_type.name, width, height, layout)
                    assert 0 <= layout["top"] < layout["bottom"] <= height, (browser_type.name, layout)
                    assert layout["hasOverflow"], (browser_type.name, layout)
                # A narrow card must wrap each field, not make it horizontally scrollable.
                page.set_viewport_size({"width": 320, "height": 480})
                expect(portal).to_have_css("max-height", "240px")
                first_card = portal.locator(".native-inline-reference").first
                expect(first_card.locator("strong")).to_have_text(references[0]["title"])
                expect(first_card.locator("small")).to_have_text(long_host)
                expect(first_card.locator("span")).to_have_text(references[0]["snippet"])
                widths = portal.evaluate("""el => {
                  const card = el.querySelector('.native-inline-reference');
                  const nodes = [el, card, ...card.children];
                  return nodes.map(node => [node.clientWidth, node.scrollWidth]);
                }""")
                assert all(0 < client and scroll <= client + 1 for client, scroll in widths), (
                    browser_type.name, widths
                )
            finally:
                browser.close()


def test_native_citation_hover_and_touch_activation_across_browser_engines() -> None:
    """Drive actual engine input against the production renderer's citation controls."""
    root = Path(__file__).resolve().parents[1]
    renderer = root / "app" / "chat_native_renderer_v1.js"
    stylesheet = root / "app" / "chat_client_v1.css"
    snapshot = {
        "version": 1,
        "revision": 82,
        "finality": "verified-final",
        "assets": [],
        "files": [],
        "root": {"tag": "div", "children": [
            {"tag": "span", "style": {"display": "inline-flex"}, "text": "Sources"},
        ]},
    }
    references = [{"url": "https://source.example.org/reference", "title": "Example reference"}]

    def render(page, native_snapshot=snapshot, native_references=references):
        page.set_content("<main><div id='native-host'></div><p id='outside'>Outside</p></main>")
        page.add_style_tag(path=str(stylesheet))
        page.add_script_tag(path=str(renderer))
        assert page.evaluate(
            """({snapshot,references}) => {
              window.lastCitationPointerType = null;
              document.addEventListener("pointerdown", event => {
                window.lastCitationPointerType = event.pointerType;
              }, true);
              return window.Chat2APINativeRendererV1.renderNativeSnapshot(
                document.querySelector("#native-host"), snapshot, references);
            }""",
            {"snapshot": native_snapshot, "references": native_references},
        )
        return page.get_by_text("Sources", exact=True), page.locator(".native-source-chip-trigger")

    with sync_playwright() as playwright:
        for browser_type in (playwright.chromium, playwright.firefox, playwright.webkit):
            browser = browser_type.launch(
                headless=True,
                args=["--no-sandbox"] if browser_type.name == "chromium" else [],
            )
            try:
                desktop = browser.new_page()
                label, trigger = render(desktop)
                label.hover()
                expect(trigger, f"{browser_type.name}: mouse hover").to_have_attribute("aria-expanded", "true")
                desktop.locator("#outside").hover()
                expect(trigger, f"{browser_type.name}: mouse departure").to_have_attribute("aria-expanded", "false")
                trigger.focus()
                desktop.keyboard.press("Tab")
                expect(desktop.locator(".native-inline-reference"), f"{browser_type.name}: Tab enters citation").to_be_focused()
                desktop.keyboard.press("Shift+Tab")
                expect(trigger, f"{browser_type.name}: Shift+Tab returns to citation trigger").to_be_focused()
                desktop_portal = desktop.locator(".native-source-chip-links")
                expect(desktop_portal).to_be_visible()
                trigger.click()  # Pin so a hover-leave cannot explain the dismissal.
                anchor = desktop.locator(".native-source-chip-with-links")
                anchor.evaluate("""chip => {
                  document.documentElement.style.scrollBehavior = "auto";
                  document.body.style.minHeight = "300vh";
                  window.scrollTo(0, Math.floor(chip.getBoundingClientRect().bottom - 4 + window.scrollY));
                  return new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve())));
                }""")
                desktop.wait_for_function("""() => {
                  const {top, bottom} = document.querySelector(".native-source-chip-with-links").getBoundingClientRect();
                  return top < 0 && bottom > 0;
                }""")
                expect(desktop_portal, f"{browser_type.name}: partially visible anchor keeps portal open").to_be_visible()
                desktop.evaluate("window.scrollTo(0, window.innerHeight)")
                desktop.wait_for_function("""() =>
                  document.querySelector(".native-source-chip-with-links").getBoundingClientRect().bottom <= 0
                """)
                expect(trigger, f"{browser_type.name}: fully offscreen anchor closes portal").to_have_attribute("aria-expanded", "false")
                expect(desktop_portal).to_be_hidden()
                desktop.evaluate("window.scrollTo(0, 0)")
                trigger.click()
                expect(desktop_portal, f"{browser_type.name}: visible anchor can reopen portal").to_be_visible()
                # Use physical keyboard events across engines: the first Escape
                # belongs to the open citation, the second to the surrounding UI.
                desktop.evaluate("""() => {
                  window.citationEscapesAtDocument = 0;
                  document.addEventListener('keydown', event => {
                    if (event.key === 'Escape') window.citationEscapesAtDocument++;
                  });
                }""")
                trigger.focus()
                desktop.keyboard.press("Tab")
                expect(desktop_portal.locator(".native-inline-reference").first).to_be_focused()
                desktop.keyboard.press("Escape")
                expect(desktop_portal, f"{browser_type.name}: Escape closes the citation").to_be_hidden()
                expect(trigger, f"{browser_type.name}: Escape restores trigger focus").to_be_focused()
                assert desktop.evaluate("window.citationEscapesAtDocument") == 0, browser_type.name
                desktop.keyboard.press("Escape")
                assert desktop.evaluate("window.citationEscapesAtDocument") == 1, browser_type.name
                expect(desktop_portal).to_be_hidden()
                trigger.click()
                expect(desktop_portal).to_be_visible()
                # Mirrors clearing the message list when switching to an empty conversation:
                # no new native render and no outside click drive cleanup.
                desktop.locator("main").evaluate("(messages) => messages.replaceChildren()")
                expect(desktop_portal, f"{browser_type.name}: orphan open portal is pruned").to_have_count(0)
                desktop.close()

                keyboard = browser.new_page()
                switch_references = [
                    {"url": "https://first.example.org/", "title": "First citation title"},
                    {"url": "https://second.example.org/", "title": "Second citation title"},
                ]
                switch_snapshot = {**snapshot, "root": {"tag": "div", "children": [
                    {"tag": "span", "style": {"display": "inline-flex"}, "text": item["title"]}
                    for item in switch_references
                ]}}
                _, triggers = render(keyboard, switch_snapshot, switch_references)
                first, second = triggers.nth(0), triggers.nth(1)
                first.focus()
                keyboard.keyboard.press("Enter")
                expect(first).to_have_attribute("aria-expanded", "true")
                second.focus()
                expect(first, f"{browser_type.name}: first citation is pinned until another activation").to_have_attribute(
                    "aria-expanded", "true"
                )
                keyboard.keyboard.press("Enter")
                expect(first, f"{browser_type.name}: activating a different citation closes the first").to_have_attribute(
                    "aria-expanded", "false"
                )
                expect(second).to_have_attribute("aria-expanded", "true")
                expect(second).to_be_focused()
                open_portal = keyboard.locator('.native-source-chip-links[data-open="true"]')
                expect(open_portal).to_have_count(1)
                expect(open_portal.locator("a")).to_have_attribute("href", switch_references[1]["url"])
                assert keyboard.evaluate("window.lastCitationPointerType") is None, browser_type.name
                keyboard.close()

                touch = browser.new_page(has_touch=True)
                label, trigger = render(touch)
                label.tap()
                assert touch.evaluate("window.lastCitationPointerType") == "touch", browser_type.name
                expect(trigger, f"{browser_type.name}: label tap is not hover").to_have_attribute("aria-expanded", "false")
                trigger.tap()
                expect(trigger, f"{browser_type.name}: trigger tap opens").to_have_attribute("aria-expanded", "true")
                expect(touch.locator(".native-inline-reference")).to_be_visible()
                trigger.tap()
                expect(trigger, f"{browser_type.name}: second tap closes").to_have_attribute("aria-expanded", "false")
                touch_portal = touch.locator(".native-source-chip-links")
                expect(touch_portal).to_have_count(1)
                expect(touch_portal).to_be_hidden()
                touch.locator("main").evaluate("(messages) => messages.replaceChildren()")
                expect(touch_portal, f"{browser_type.name}: orphan hidden portal is pruned").to_have_count(0)
            finally:
                browser.close()


def test_web_chat_composer_and_account_footer_stay_inside_resized_viewport() -> None:
    css = (Path(__file__).resolve().parents[1] / "app" / "chat_client_v1.css").read_text(encoding="utf-8")
    history = "".join(
        f'<button class="conversation-item"><span class="conversation-title">历史会话 {index}</span></button>'
        for index in range(24)
    )
    html = f"""<!doctype html>
    <html><head><meta charset="utf-8"><style>{css}</style></head>
    <body><div class="app-shell">
      <aside class="sidebar">
        <div class="sidebar-top"><a class="brand" href="#">ChatGPT</a></div>
        <nav class="sidebar-tools">
          <button class="sidebar-nav-button">新对话</button>
          <button class="sidebar-nav-button">我的 Dot</button>
          <button class="sidebar-nav-button">插件</button>
          <button class="sidebar-nav-button">资料库</button>
        </nav>
        <div class="history-label">最近</div>
        <nav class="conversation-list">{history}</nav>
        <div class="sidebar-spacer"></div>
        <div class="sidebar-account"><div class="account-row">
          <button class="account-menu-trigger"><span class="avatar">A</span>
            <span class="account-meta"><span class="account-name">admin</span>
              <span class="account-subtitle">admin@example.org</span></span>
          </button>
        </div></div>
      </aside>
      <main class="main-panel">
        <header class="topbar"><div class="topbar-left">
          <button class="icon-button sidebar-collapse">☰</button><span>ChatGPT</span>
        </div><div class="topbar-theme-control">主题</div></header>
        <section class="chat-screen"><div class="messages">
          <article class="message assistant"><div class="message-content">
            <div class="message-body">响应式布局回归内容</div>
          </div></article>
        </div></section>
        <footer class="composer-area"><div class="composer-wrap">
          <div class="composer"><textarea aria-label="询问 ChatGPT"></textarea>
            <div class="composer-bottom"><span class="composer-hint">Enter 发送</span>
              <div class="composer-controls"><button class="send-button">↑</button></div>
            </div>
          </div><div class="composer-disclaimer">使用说明</div>
        </div></footer>
      </main>
    </div></body></html>"""
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=["--no-sandbox"])
        page = browser.new_page(viewport={"width": 1366, "height": 768})
        try:
            page.set_content(html, wait_until="domcontentloaded")
            for width, height in ((1366, 768), (900, 560), (700, 500), (390, 480)):
                page.set_viewport_size({"width": width, "height": height})
                page.wait_for_timeout(40)
                metrics = page.evaluate("""() => {
                  const composer = document.querySelector('.composer-area').getBoundingClientRect();
                  const chat = document.querySelector('.chat-screen').getBoundingClientRect();
                  const account = document.querySelector('.sidebar-account').getBoundingClientRect();
                  return {
                    viewportHeight: window.innerHeight,
                    composerTop: composer.top,
                    composerBottom: composer.bottom,
                    composerHeight: composer.height,
                    chatHeight: chat.height,
                    accountBottom: account.bottom,
                    accountTop: account.top,
                    historyBottom: document.querySelector('.conversation-list').getBoundingClientRect().bottom,
                    historyRowHeight: document.querySelector('.conversation-item').getBoundingClientRect().height,
                    documentHeight: document.documentElement.scrollHeight,
                    bodyHeight: document.body.scrollHeight,
                  };
                }""")
                assert metrics["composerHeight"] > 0, (width, height, metrics)
                assert metrics["composerTop"] >= 0, (width, height, metrics)
                assert metrics["composerBottom"] <= height + 1, (width, height, metrics)
                assert metrics["chatHeight"] > 0, (width, height, metrics)
                assert metrics["documentHeight"] <= height + 1, (width, height, metrics)
                assert metrics["bodyHeight"] <= height + 1, (width, height, metrics)
                if width > 760:
                    assert metrics["accountBottom"] <= height + 1, (width, height, metrics)
                    assert 0 <= metrics["accountTop"] - metrics["historyBottom"] <= 20, (width, height, metrics)
                    assert metrics["historyRowHeight"] >= 38, (width, height, metrics)
        finally:
            browser.close()


def test_native_code_toolbar_actions_fit_in_a_narrow_card() -> None:
    root = Path(__file__).resolve().parents[1]
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=["--no-sandbox"])
        try:
            page = browser.new_page()
            page.set_content('<div id="native-host" style="width:100px"></div>')
            page.add_style_tag(path=str(root / "app" / "chat_client_v1.css"))
            page.add_script_tag(path=str(root / "app" / "chat_native_renderer_v1.js"))
            assert page.evaluate(r"""() => window.Chat2APINativeRendererV1.renderNativeSnapshot(
              document.querySelector('#native-host'),
              {version: 1, revision: 7, finality: 'verified-final', assets: [], files: [],
               root: {tag: 'pre', children: [{tag: 'code', text: 'def f():\n    return 1'}]}})""")
            card = page.locator(".native-code-block")
            for width in (100, 360):
                page.locator("#native-host").evaluate("(el, width) => el.style.width = width + 'px'", width)
                assert card.evaluate("""node => {
                  const card = node.getBoundingClientRect();
                  const buttons = [...node.querySelectorAll('.native-code-actions button')];
                  return buttons.length === 2 && buttons.every(button => {
                    const rect = button.getBoundingClientRect();
                    return rect.width > 0 && rect.left >= card.left && rect.right <= card.right;
                  });
                }"""), width
            page.locator("#native-host").evaluate("el => el.style.width = '100px'")
            page.get_by_role("button", name="自动换行").click()
            expect(page.get_by_role("button", name="取消换行")).to_have_attribute("aria-pressed", "true")
        finally:
            browser.close()
