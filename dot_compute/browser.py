"""Render an offline HTML snapshot inside an outer gVisor sandbox."""
import html.parser
import subprocess
import sys
from pathlib import Path


class VisibleText(html.parser.HTMLParser):
    def __init__(self):
        super().__init__()
        self.skip = 0
        self.text = []

    def handle_starttag(self,tag,attrs):
        if tag in {"script","style","template","noscript"}:
            self.skip += 1

    def handle_endtag(self,tag):
        if tag in {"script","style","template","noscript"}:
            self.skip = max(0,self.skip-1)

    def handle_data(self,data):
        if not self.skip and data.strip():
            self.text.append(data.strip())


def main():
    data = sys.stdin.buffer.read(256*1024+1)
    if len(data)>256*1024:
        raise ValueError("Snapshot too large")
    page = Path("/tmp/snapshot.html")
    # Script and network are disabled by policy; no remote assets or credentials.
    page.write_bytes(b'<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'; img-src data:">' + data)
    # Chromium's inner sandbox may not initialize under gVisor. The mandatory
    # outer runsc container is the security boundary. Never run this on host.
    result = subprocess.run(["chromium","--headless","--no-sandbox","--disable-gpu",
                             "--disable-dev-shm-usage","--disable-background-networking",
                             "--no-first-run","--user-data-dir=/tmp/chromium",
                             "--dump-dom",page.as_uri()],
                            stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=22,check=True)
    parser = VisibleText()
    parser.feed(result.stdout[:512*1024].decode("utf-8","replace"))
    print("\n".join(parser.text)[:10000])


if __name__ == "__main__":
    main()
