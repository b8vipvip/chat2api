"""Browser DOM regression of bounded Markdown display, using only local fixtures."""
from pathlib import Path

from playwright.sync_api import sync_playwright


RENDERER = Path(__file__).resolve().parents[1] / "app" / "chat_renderer_v2.js"


def test_bounded_markdown_display_in_chromium_firefox_webkit() -> None:
    # The fixture runs the checked-in renderer in a fresh isolated page. It
    # never starts a model request, reads a conversation, or accesses a real
    # account. A complete line is a positive control for each clipped case.
    with sync_playwright() as playwright:
        for engine_name in ("chromium", "firefox", "webkit"):
            engine = getattr(playwright, engine_name)
            browser = engine.launch(
                headless=True,
                args=["--no-sandbox"] if engine_name == "chromium" else [],
            )
            try:
                page = browser.new_page()
                page.set_content('<main id="fixture"></main>')
                page.add_script_tag(path=str(RENDERER))
                result = page.evaluate(r"""() => {
                  const renderer = window.Chat2APISafeRenderer;
                  const host = document.getElementById("fixture");
                  const render = (source) => {
                    host.replaceChildren();
                    renderer.renderMarkdown(host, source);
                    const count = selector => host.querySelectorAll(selector).length;
                    return {
                      tables: count("table"), rows: count("tbody tr"),
                      math: count(".math-block, .math-fallback"),
                      buttons: count("button"), code: count(".code-block"),
                      links: Array.from(host.querySelectorAll("a"), a => a.href),
                      literal: host.textContent,
                      body: host.firstElementChild?.textContent || "",
                      truncated: count(".render-truncated"),
                    };
                  };
                  const cut = (tail, suffix) =>
                    render("x".repeat(120000 - tail.length - 2) + "\n\n" + tail + suffix);
                  const table = "| one | two |\n| --- | --- |";
                  const row = "| a | b |";
                  const url = "See https://example.org/complete and https://example.org/par";
                  const fence = String.fromCharCode(96).repeat(3) + "py";
                  const snapshot = {
                    delimiterCut: cut(table, " literal continuation"),
                    delimiterComplete: cut(table, "\n" + row),
                    rowCut: cut(table + "\n" + row + "\n| partial |", " more |"),
                    formulaCut: cut("$$a+b$$", " continuation"),
                    formulaComplete: cut("$$a+b$$", "\nnext"),
                    unicodeCut: render("x".repeat(119999) + "😀" + "rest"),
                    urlCut: cut(url, "tial"),
                    urlComplete: cut(url, "\nnext"),
                    fenceCut: cut(fence, "thon\nprint(1)"),
                    fenceComplete: cut(fence, "\nprint(1)"),
                  };
                  host.replaceChildren();
                  const inert = renderer.renderInertTablePreview(
                    host, table + "\n| https://example.org/received | literal |"
                  );
                  snapshot.inert = {accepted: inert,
                    tables: host.querySelectorAll("table").length,
                    links: host.querySelectorAll("a").length,
                    actions: host.querySelectorAll("button,input,select,textarea").length};
                  // Return only assertion-sized results, not huge bodies.
                  for (const [key, value] of Object.entries(snapshot)) {
                    if ("literal" in value) {
                      value.tail = value.literal.slice(-180);
                      value.bodyLength = value.body.length;
                      value.unpairedEnd = /[\uD800-\uDBFF]$/.test(value.body);
                      delete value.literal;
                      delete value.body;
                    }
                  }
                  return snapshot;
                }""")
                assert result["delimiterCut"]["tables"] == 0, engine_name
                assert "| --- | --- |" in result["delimiterCut"]["tail"], engine_name
                assert result["delimiterComplete"]["tables"] == 1, engine_name
                assert result["rowCut"]["rows"] == 1, engine_name
                assert "| partial |" in result["rowCut"]["tail"], engine_name
                assert result["formulaCut"]["math"] == 0, engine_name
                assert "$$a+b$$" in result["formulaCut"]["tail"], engine_name
                assert result["formulaComplete"]["math"] == 1, engine_name
                assert result["unicodeCut"]["bodyLength"] == 119999, engine_name
                assert not result["unicodeCut"]["unpairedEnd"], engine_name
                assert result["urlCut"]["links"] == ["https://example.org/complete"], engine_name
                assert "https://example.org/par" in result["urlCut"]["tail"], engine_name
                assert result["urlComplete"]["links"] == [
                    "https://example.org/complete", "https://example.org/par"
                ], engine_name
                assert result["fenceCut"]["code"] == result["fenceCut"]["buttons"] == 0, engine_name
                assert "```py" in result["fenceCut"]["tail"], engine_name
                assert result["fenceComplete"]["code"] == 1, engine_name
                assert result["fenceComplete"]["buttons"] == 2, engine_name
                assert result["inert"] == {"accepted": True, "tables": 1, "links": 0, "actions": 0}, engine_name
                for key in ("delimiterCut", "rowCut", "formulaCut", "unicodeCut", "urlCut", "fenceCut"):
                    assert result[key]["truncated"] == 1, (engine_name, key)
            finally:
                browser.close()
