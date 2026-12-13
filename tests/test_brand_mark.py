"""Check the shipped web and Android icons against the cap source (#195)."""
import base64
import json
import sys
from pathlib import Path
from xml.etree import ElementTree

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.build_mark import WEB, vectors  # noqa: E402


def main():
    for file, expected in vectors():
        assert file.read_text(encoding="utf-8") == expected, file
        print("PASS generated", file.name)
    path = ElementTree.parse(WEB / "mark.svg").getroot()[0]
    assert path.get("fill") == "currentColor"
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        page.goto((WEB / "mark.svg").as_uri())
        radius = page.evaluate("""() => {
            const path = document.querySelector('path');
            let r = 0;
            for (let i = 0; i <= path.getTotalLength(); i += 0.1) {
                const {x, y} = path.getPointAtLength(i);
                r = Math.max(r, Math.hypot(x - 32, y - 32));
            }
            return r;
        }""")
        assert 0 < radius <= 33, radius
        print("PASS Android 66dp safe circle", radius)
        manifest = json.loads((WEB / "manifest.json").read_text())
        icons = {row["src"]: row["sizes"] for row in manifest["icons"]}
        assert any(row.get("purpose") == "maskable" for row in manifest["icons"])
        icons["apple-touch-icon.png"] = "180x180"
        for name, size in icons.items():
            page.goto((WEB / name).as_uri())
            actual = page.locator("img").evaluate("i => i.naturalWidth + 'x' + i.naturalHeight")
            assert actual == size, name
            if name == "maskable.png":
                data = base64.b64encode((WEB / name).read_bytes()).decode()
                edge = page.evaluate("""async data => {
                    const img = new Image();
                    img.src = 'data:image/png;base64,' + data;
                    await img.decode();
                    const n = img.width;
                    const canvas = document.createElement('canvas');
                    canvas.width = canvas.height = n;
                    const ctx = canvas.getContext('2d');
                    ctx.drawImage(img, 0, 0);
                    const pixels = ctx.getImageData(0, 0, n, n).data;
                    let r = 0;
                    for (let i = 0; i < n*n; i++) {
                        if (pixels[4*i] !== pixels[0])
                            r = Math.max(r, Math.hypot(i%n + .5 - n/2, Math.floor(i/n) + .5 - n/2));
                    }
                    return r/n;
                }""", data)
                assert 0 < edge <= 0.4, edge
                print("PASS maskable safe circle", edge)
            print("PASS", name, size)
        browser.close()


if __name__ == "__main__":
    main()
