from pathlib import Path

import pytest
from playwright.sync_api import expect, sync_playwright


ROOT = Path(__file__).resolve().parents[1]
CITATION = {
    "version": 1, "revision": 82, "finality": "verified-final", "assets": [], "files": [],
    "root": {"tag": "div", "children": [
        {"tag": "span", "style": {"display": "inline-flex"}, "text": "Sources"},
    ]},
}
REFERENCES = [
    {"url": "https://source.example.org/alpha", "title": "Reference Alpha"},
    {"url": "https://source.example.net/beta", "title": "Reference Beta"},
]
MODAL = {
    "version": 1, "revision": 61, "finality": "verified-final", "assets": [], "files": [],
    "root": {"tag": "div", "children": [
        {"tag": "button", "interaction_id": "nc_61_1", "control": {
            "kind": "toggle", "label": "More actions", "disabled": False, "pressed": True,
            "role": "disclosure", "popup_kind": "dialog",
        }},
        {"tag": "div", "control": {
            "kind": "dialog", "label": "Export options", "modal": True, "open": True,
            "source_id": "portal-export-dialog", "trigger_interaction_id": "nc_61_1",
        }, "children": [
            {"tag": "button", "interaction_id": "nc_61_2", "control": {
                "kind": "action", "label": "Confirm export", "disabled": False,
            }},
        ]},
    ]},
}


def render(page, host, snapshot, references):
    assert page.evaluate(
        """([host, snapshot, references]) => Chat2APINativeRendererV1.renderNativeSnapshot(
            document.querySelector(host), snapshot, references)""",
        [host, snapshot, references],
    )


@pytest.mark.parametrize("engine", ("chromium", "firefox", "webkit"))
def test_citation_tab_order_and_modal_precedence(engine):
    with sync_playwright() as playwright:
        browser = getattr(playwright, engine).launch(
            headless=True, args=["--no-sandbox"] if engine == "chromium" else [],
        )
        try:
            page = browser.new_page()
            page.route("**/*", lambda route: route.abort())
            page.set_default_timeout(5000)
            page.set_content(
                '<main><button id="previous">Previous</button><div id="citation"></div>'
                '<button id="next">Next</button><div id="modal"></div></main>'
            )
            page.add_style_tag(path=ROOT / "app/chat_client_v1.css")
            page.add_script_tag(path=ROOT / "app/chat_native_renderer_v1.js")
            render(page, "#citation", CITATION, REFERENCES)
            trigger = page.locator(".native-source-chip-trigger")
            links = page.locator(".native-source-chip-links a")
            trigger.focus()
            page.keyboard.press("Enter")
            expect(trigger).to_have_attribute("aria-expanded", "true")
            expect(links).to_have_count(2)
            for key, focused in (
                ("Tab", links.first), ("Tab", links.last), ("Tab", page.locator("#next")),
                ("Shift+Tab", links.last), ("Shift+Tab", links.first), ("Shift+Tab", trigger),
                ("Shift+Tab", page.locator("#previous")), ("Tab", trigger),
            ):
                page.keyboard.press(key)
                expect(focused).to_be_focused()

            page.keyboard.press("Tab")
            expect(links.first).to_be_focused()
            page.keyboard.press("Escape")
            expect(trigger).to_be_focused()
            expect(trigger).to_have_attribute("aria-expanded", "false")

            page.keyboard.press("Enter")
            coords = links.first.bounding_box()
            assert coords is not None
            render(page, "#modal", MODAL, [])
            expect(page.get_by_role("button", name="Confirm export")).to_be_focused()
            assert page.evaluate(
                """([x, y]) => !!document.elementFromPoint(x, y)
                    ?.closest('.native-dialog-portal-overlay')""",
                [coords["x"] + coords["width"] / 2, coords["y"] + coords["height"] / 2],
            )
            expect(trigger).to_have_attribute("aria-expanded", "false")
            page.locator("#modal").evaluate("host => host.replaceChildren()")
            expect(page.locator(".native-dialog-portal-overlay")).to_have_count(0)
            trigger.focus()
            page.keyboard.press("Tab")
            expect(links.first).to_be_focused()
            page.locator("#citation").evaluate("host => host.replaceChildren()")
            expect(page.locator(".native-source-chip-links")).to_have_count(0)
        finally:
            browser.close()


def test_citation_falls_back_when_browser_ignores_popover_source():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=["--no-sandbox"])
        try:
            page = browser.new_page()
            page.route("**/*", lambda route: route.abort())
            page.set_content('<main id="citation"></main>')
            page.evaluate("""() => {
                const original = HTMLElement.prototype.showPopover;
                HTMLElement.prototype.showPopover = function () { return original.call(this); };
            }""")
            page.add_style_tag(path=ROOT / "app/chat_client_v1.css")
            page.add_script_tag(path=ROOT / "app/chat_native_renderer_v1.js")
            render(page, "#citation", CITATION, REFERENCES)
            trigger = page.locator(".native-source-chip-trigger")
            trigger.focus()
            page.keyboard.press("Enter")
            portal = page.locator(".native-source-chip-links")
            assert portal.get_attribute("popover") is None
            expect(portal).to_be_visible()
            page.keyboard.press("Tab")
            expect(portal.locator("a").first).to_be_focused()
            page.keyboard.press("Escape")
            expect(trigger).to_be_focused()
            expect(portal).to_be_hidden()
        finally:
            browser.close()
