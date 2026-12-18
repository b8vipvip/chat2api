"""Browser coverage of mixed native rich content, without any live upstream."""
from pathlib import Path
import struct
import zlib

import pytest
from playwright.sync_api import sync_playwright


def _synthetic_png() -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data)))

    width, height = 64, 48
    pixels = (b"\x00" + b"\x30\x60\xc0" * width) * height
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (b"\x89PNG\x0d\x0a\x1a\x0a" + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(pixels)) + chunk(b"IEND", b""))


@pytest.mark.parametrize("engine", ["chromium", "firefox", "webkit"])
def test_mode1_mixed_snapshot_loads_image_cards_quote_and_deduplicates_sources(engine: str) -> None:
    origin = "http://127.0.0.1:8765"
    image_path = "/api/media/media_123456/token_12345678"
    ready_path = "/api/generated-files/abcdef/token_12345678"
    contents = Path(__file__).resolve().parents[1] / "app"
    with sync_playwright() as pw:
        browser = getattr(pw, engine).launch(
            headless=True, args=["--no-sandbox"] if engine == "chromium" else [],
        )
        try:
            page = browser.new_page(viewport={"width": 380, "height": 660})
            page.route(origin + "/fixture", lambda route: route.fulfill(
                content_type="text/html", body='<main id="host" style="width:300px"></main>',
            ))
            page.route(origin + image_path, lambda route: route.fulfill(
                content_type="image/png", body=_synthetic_png(),
            ))
            page.goto(origin + "/fixture")
            page.add_style_tag(path=str(contents / "chat_client_v1.css"))
            page.add_script_tag(path=str(contents / "chat_native_renderer_v1.js"))
            assert page.evaluate(
                """([imagePath, filePath]) => Chat2APINativeRendererV1.renderNativeSnapshot(
                 document.querySelector("#host"), {
                  version:1, revision:1, finality:"verified-final",
                  assets:[location.origin+imagePath],
                  files:[
                   {filename:"report.pdf",url:location.origin+filePath,status:"ready",bytes:42,mime_type:"application/pdf"},
                   {filename:"chart.png",status:"processing"},
                  ],
                  root:{tag:"div",children:[
                   {tag:"blockquote",children:[{tag:"p",text:"Sample quote"}]},
                   {tag:"img",media_index:0,intrinsic_width:64,intrinsic_height:48},
                   {tag:"a",href:"https://example.org/source",text:"Inline citation"},
                  ]}
                 }, [
                  {url:"https://example.org/source",title:"Inline citation"},
                  {url:"https://docs.example.org/second",title:"Distinct source",snippet:"Source summary"},
                  {url:"https://docs.example.org:443/second",title:"Duplicate source"},
                 ])""",
                [image_path, ready_path],
            )
            image = page.locator("#host img")
            image.scroll_into_view_if_needed()
            page.wait_for_function(
                "() => {const img=document.querySelector('#host img'); return img?.complete && img.naturalWidth===64;}"
            )
            assert image.bounding_box()["width"] <= 300
            assert page.locator("#host blockquote").inner_text() == "Sample quote"
            cards = page.locator(".native-generated-file")
            assert cards.count() == 2
            assert cards.nth(0).get_by_role("link", name="report.pdf").get_attribute("href") == origin + ready_path
            assert cards.nth(1).get_by_role("link").count() == 0
            assert "文件归档中" in cards.nth(1).inner_text()
            assert page.locator('a[href="https://example.org/source"]').count() == 1
            footer = page.locator(".native-source-reference")
            assert footer.count() == 1
            assert "Distinct source" in footer.inner_text()
            assert "Source summary" in footer.inner_text()
            assert footer.get_attribute("href") == "https://docs.example.org/second"
        finally:
            browser.close()
