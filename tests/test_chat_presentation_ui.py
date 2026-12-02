"""End-to-end regression + visual verification for chat flow, URL linking,
workspace path detection, and unified sandboxed file previews.

Covers:
1. Exchange machinery pinned to the top of each exchange (even for legacy
   split tool_call -> card -> tool_result histories), collapsed by default,
   zero raw top-level .tool rows.
2. Bare and explicit URL hyperlinking across markdown prose, tables,
   blockquotes, and card components (text, stat detail, factset, table, meta),
   preserving trailing punctuation and blocking javascript:/script injection.
3. Server /api/files/resolve & /api/files/raw owner scoping, sandbox jailing,
   symlink/traversal refusal, and sandboxed CSP headers.
4. Client workspace path existence probing: renders expandable thumbnail cards
   with download for existing files only (never missing files), and opens
   consistent in-app previews for HTML (sandboxed, scripts blocked), PDF,
   image, audio, markdown, CSV table, JSON, and code.
5. Responsive zero-overflow checks across desktop, tablet, portrait phone,
   and landscape phone (max-height <= 520px) in light and dark themes.
"""
from __future__ import annotations

import io
import os
import struct
import sys
import wave
from pathlib import Path

import requests
from journey_kit import Env
from PIL import Image
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
SHOT_DIR = Path(os.environ.get("TB_SHOT_DIR", str(ROOT / "shots" / "chat-presentation")))
RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"{'PASS' if ok else 'FAIL'} {name}" + (f" [{detail[:160]}]" if detail else ""))


def make_png() -> bytes:
    buf = io.BytesIO()
    img = Image.new("RGB", (320, 200), (37, 84, 232))
    for x in range(40, 280):
        for y in range(40, 160):
            img.putpixel((x, y), (240, 245, 255))
    img.save(buf, "PNG")
    return buf.getvalue()


def make_wav() -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(8000)
        wf.writeframes(struct.pack("<" + "h" * 800, *([0] * 800)))
    return buf.getvalue()


def make_pdf() -> bytes:
    return (
        b"%PDF-1.4\n"
        b"1 0 obj<< /Type /Catalog /Pages 2 0 R >>endobj\n"
        b"2 0 obj<< /Type /Pages /Kids [3 0 R] /Count 1 >>endobj\n"
        b"3 0 obj<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 200] "
        b"/Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>endobj\n"
        b"4 0 obj<< /Length 44 >>stream\nBT /F1 18 Tf 40 120 Td (Troubadour PDF) Tj ET\nendstream endobj\n"
        b"5 0 obj<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>endobj\n"
        b"xref\n0 6\n0000000000 65535 f \n"
        b"0000000009 00000 n \n0000000058 00000 n \n0000000115 00000 n \n"
        b"0000000241 00000 n \n0000000335 00000 n \n"
        b"trailer<< /Size 6 /Root 1 0 R >>\nstartxref\n405\n%%EOF\n"
    )


HTML_DOC = """<!doctype html>
<html><head><style>
body { font-family: system-ui, sans-serif; padding: 24px; background: #f8fafc; color: #0f172a; }
h1 { color: #2554e8; margin: 0 0 12px; }
.pill { display: inline-block; padding: 4px 10px; border-radius: 999px; background: #dbeafe; color: #1d4ed8; }
</style></head>
<body>
<h1>Quarterly Summary</h1>
<span class="pill">Sandboxed HTML OK</span>
<p>Rendered cleanly with zero script privileges.</p>
<script>window.__htmlPreviewXss = true; try { parent.__htmlPreviewXss = true; } catch (e) {}</script>
</body></html>
"""

FILES_SPEC = {
    "report.html": HTML_DOC.encode("utf-8"),
    "brief.pdf": make_pdf(),
    "chart.png": make_png(),
    "tone.wav": make_wav(),
    "notes.md": b"# Release Notes\n\n- Improved chat presentation\n- See https://notes.example.test/v2\n",
    "metrics.csv": b"Metric,Value,Link\nLatency,42ms,https://metrics.example.test/latency\nUptime,99.9%,https://metrics.example.test/uptime\n",
    "config.json": b'{"service":"troubadour","preview":true,"formats":["html","pdf","image","audio"]}',
    "artifacts/helper.py": b"def greet(name: str) -> str:\n    return f'hello {name}'\n",
}


def seed(store, uid, chat_id):
    store.claim_greeting(uid)
    ws = Path(os.environ["TROUBADOUR_SANDBOX_ROOT"]) / str(uid) / "config" / "workspace"
    for rel, data in FILES_SPEC.items():
        p = ws / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    # Also create an outside file + symlink inside workspace to verify jail blocks symlink escape.
    outside = Path(os.environ["TROUBADOUR_SANDBOX_ROOT"]) / "outside-secret.txt"
    outside.write_text("top secret outside jail")
    try:
        (ws / "escape.txt").symlink_to(outside)
    except OSError:
        pass

    # Seed an exchange including a legacy split tool_call -> card -> tool_result
    # followed by another tool call, proving ALL machinery still pins to the top.
    store.events_append(chat_id, "user_message", {"text": "Build the report and show me everything."})
    store.events_append(chat_id, "thinking", {"text": "Gathering data and generating files.", "ms": 2000, "words": 5})
    store.events_append(chat_id, "tool_call", {"call_id": "c1", "name": "web.fetch", "args": {"url": "https://api.example.test"}})
    store.events_append(chat_id, "tool_result", {"call_id": "c1", "name": "web.fetch", "ok": True, "output": "200 OK"})
    store.events_append(chat_id, "tool_call", {"call_id": "c2", "name": "card.emit", "args": {"spec": {"omitted": "rendered separately"}}})
    store.events_append(chat_id, "card", {
        "spec": {
            "version": 1,
            "title": "Build Overview",
            "size": "wide",
            "components": [
                {"type": "stat", "label": "Pass Rate", "value": "99.9%", "detail": "See https://status.example.test/live"},
                {"type": "factset", "facts": [
                    {"label": "Docs", "value": "https://docs.example.test/guide_(v2)."},
                    {"label": "Script Test", "value": "<script>alert(1)</script>"},
                ]},
                {"type": "table", "columns": ["Service", "Endpoint"], "rows": [
                    ["Primary", "https://primary.example.test/health"],
                ]},
                {"type": "text", "text": "Dashboard at https://dash.example.test/overview"},
            ],
        },
        "source": "https://source.example.test/feed",
        "as_of": "2026-12-01",
    })
    store.events_append(chat_id, "tool_result", {"call_id": "c2", "name": "card.emit", "ok": True, "output": "Card shown: 4 components, 0 plotted points."})
    store.events_append(chat_id, "tool_call", {"call_id": "c3", "name": "shell", "args": {"cmd": "ls workspace"}})
    store.events_append(chat_id, "tool_result", {"call_id": "c3", "name": "shell", "ok": True, "output": "report.html brief.pdf"})
    store.events_append(chat_id, "assistant_message", {
        "text": (
            "All deliverables are ready (see https://example.test/docs_(v2)).\n\n"
            "> Reference: https://quote.example.test/spec and javascript:alert(1)\n\n"
            "| Artifact | Link |\n"
            "|---|---|\n"
            "| Portal | https://table.example.test/home |\n\n"
            "Generated files:\n"
            "- `/home/guest/workspace/report.html`\n"
            "- `/home/guest/workspace/brief.pdf`\n"
            "- `/home/guest/workspace/chart.png`\n"
            "- `/home/guest/workspace/tone.wav`\n"
            "- `workspace/notes.md`\n"
            "- `workspace/metrics.csv`\n"
            "- `/workspace/config.json`\n"
            "- `artifacts/helper.py`\n"
            "- `/home/guest/workspace/does-not-exist.pdf`\n"
            "- `/home/guest/workspace/escape.txt`\n"
        )
    })


def verify_api(env: Env) -> None:
    s_owner = requests.Session()
    s_owner.cookies.set("tb_session", env.cookie)
    res = s_owner.post(f"{env.base}/api/files/resolve", json={"paths": [
        "/home/guest/workspace/report.html",
        "workspace/brief.pdf",
        "workspace/does-not-exist.pdf",
        "workspace/../../etc/passwd",
        "/etc/passwd",
        "/home/guest/workspace/escape.txt",
        "artifacts/helper.py",
    ]}, timeout=10)
    check("api: resolve returns 200", res.status_code == 200, res.text[:120])
    items = res.json().get("items", [])
    names = [it["name"] for it in items]
    check("api: resolve keeps existing workspace files and rejects missing/traversal/symlink",
          names == ["report.html", "brief.pdf", "helper.py"], str(names))

    r_html_inline = s_owner.get(f"{env.base}/api/files/raw?path=workspace/report.html&inline=1", timeout=10)
    csp = r_html_inline.headers.get("content-security-policy", "")
    check("api: inline HTML carries sandboxed zero-script CSP and nosniff",
          r_html_inline.status_code == 200
          and "text/html" in r_html_inline.headers.get("content-type", "")
          and r_html_inline.headers.get("content-disposition", "").startswith("inline")
          and r_html_inline.headers.get("x-content-type-options") == "nosniff"
          and "sandbox" in csp and "default-src 'none'" in csp,
          f"cd={r_html_inline.headers.get('content-disposition')} csp={csp}")

    r_html_dl = s_owner.get(f"{env.base}/api/files/raw?path=workspace/report.html", timeout=10)
    check("api: default raw route forces attachment download",
          r_html_dl.status_code == 200
          and r_html_dl.headers.get("content-disposition", "").startswith("attachment"))

    r_escape = s_owner.get(f"{env.base}/api/files/raw?path=workspace/escape.txt&inline=1", timeout=10)
    check("api: symlink outside workspace returns 404", r_escape.status_code == 404, str(r_escape.status_code))

    # Another authenticated user must not see or fetch owner's files.
    s_other = requests.Session()
    reg = s_other.post(f"{env.base}/api/register",
                       json={"email": "other-prev@example.test", "password": "other-password-1"},
                       timeout=10)
    assert reg.status_code == 201, reg.text
    r_other_res = s_other.post(f"{env.base}/api/files/resolve",
                               json={"paths": ["/home/guest/workspace/report.html"]}, timeout=10)
    r_other_raw = s_other.get(f"{env.base}/api/files/raw?path=workspace/report.html&inline=1", timeout=10)
    check("api: cross-account resolve is empty and raw is 404",
          r_other_res.json().get("items") == [] and r_other_raw.status_code == 404,
          f"items={r_other_res.json()} raw={r_other_raw.status_code}")


def verify_ui(env: Env) -> None:
    SHOT_DIR.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        # --- Desktop 1280x800 Light (with REAL CSP enforced!) ---
        ctx = browser.new_context(viewport={"width": 1280, "height": 800}, service_workers="block")
        ctx.add_cookies([{"name": "tb_session", "value": env.new_cookie(), "url": env.base}])
        ctx.add_init_script("""
          localStorage.setItem('tb-theme', 'light');
          window.__csp = [];
          document.addEventListener('securitypolicyviolation', (e) =>
            window.__csp.push(e.violatedDirective + ' ' + (e.blockedURI || '')));
        """)
        page = ctx.new_page()
        page.goto(env.base, wait_until="domcontentloaded")
        page.wait_for_selector(".file-card", timeout=15000)
        page.wait_for_timeout(600)

        # 1. Exchange ordering: single collapsed actgroup strictly BEFORE card and agent bubble
        order = page.evaluate("""() => {
          const kids = [...document.querySelectorAll('.chat__inner > *')];
          const cls = kids.map((n) => n.className);
          const gIdx = kids.findIndex((n) => n.classList.contains('actgroup'));
          const cIdx = kids.findIndex((n) => n.classList.contains('chat-card'));
          const aIdx = kids.findIndex((n) => n.classList.contains('bubble--agent'));
          const rawTopTools = kids.filter((n) => n.classList.contains('tool')).length;
          const groups = document.querySelectorAll('.actgroup').length;
          const open = !!document.querySelector('.actgroup[open]');
          return { cls, gIdx, cIdx, aIdx, rawTopTools, groups, open };
        }""")
        check("ui: single closed actgroup pinned strictly above card and reply, zero raw top tools",
              order["groups"] == 1 and not order["open"] and order["rawTopTools"] == 0
              and 0 < order["gIdx"] < order["cIdx"] < order["aIdx"],
              str(order))

        # 2. URL hyperlinking across prose, table, blockquote, and card
        links = page.evaluate("""() => {
          const hrefs = (sel) => [...document.querySelectorAll(sel)].map((a) => ({
            href: a.getAttribute('href'), text: a.textContent,
            target: a.getAttribute('target'), rel: a.getAttribute('rel') || ''
          }));
          const prose = hrefs('.bubble--agent .b__body > p a');
          const table = hrefs('.bubble--agent table.md__tbl a');
          const quote = hrefs('.bubble--agent blockquote.md__bq a');
          const card = hrefs('.chat-card a');
          const jsLinks = [...document.querySelectorAll('a[href^="javascript:"]')].length;
          const scripts = document.querySelectorAll('.chat__inner script').length;
          const pText = document.querySelector('.bubble--agent .b__body > p')?.textContent || '';
          return { prose, table, quote, card, jsLinks, scripts, pText };
        }""")
        check("ui: prose bare URL linked with balanced parens and trailing punctuation kept",
              any(x["href"] == "https://example.test/docs_(v2)" for x in links["prose"])
              and links["pText"].endswith("))."),
              str(links["prose"]) + " | " + links["pText"])
        check("ui: markdown table and blockquote URLs hyperlinked",
              any(x["href"] == "https://table.example.test/home" for x in links["table"])
              and any(x["href"] == "https://quote.example.test/spec" for x in links["quote"]),
              f"tbl={links['table']} bq={links['quote']}")
        card_hrefs = {x["href"] for x in links["card"]}
        check("ui: card stat/factset/table/text/source URLs all hyperlinked safely",
              {"https://status.example.test/live", "https://docs.example.test/guide_(v2)",
               "https://primary.example.test/health", "https://dash.example.test/overview",
               "https://source.example.test/feed"}.issubset(card_hrefs)
              and all(x["target"] == "_blank" and "noopener" in x["rel"] for x in links["card"]),
              str(card_hrefs))
        check("ui: zero javascript: links and zero injected scripts",
              links["jsLinks"] == 0 and links["scripts"] == 0)

        # 3. Artifact path thumbnails: existing files shown, missing/escape omitted
        cards_info = page.evaluate("""() => [...document.querySelectorAll('.file-card')].map((c) => ({
          name: c.querySelector('.file-card__name')?.textContent,
          hasImg: !!c.querySelector('.file-card__thumb img'),
          imgW: c.querySelector('.file-card__thumb img')?.naturalWidth || 0,
          dlHref: c.querySelector('a.file-card__dl')?.getAttribute('href') || '',
          dlAttr: c.querySelector('a.file-card__dl')?.getAttribute('download') || '',
        }))""")
        card_names = [c["name"] for c in cards_info]
        expected_names = ["report.html", "brief.pdf", "chart.png", "tone.wav",
                          "notes.md", "metrics.csv", "config.json", "helper.py"]
        check("ui: thumbnails rendered for all 8 existing files and 0 missing/escaped files",
              card_names == expected_names
              and "does-not-exist.pdf" not in card_names
              and "escape.txt" not in card_names,
              str(card_names))
        img_card = next((c for c in cards_info if c["name"] == "chart.png"), None)
        check("ui: image card renders real thumbnail and every card has download anchor",
              bool(img_card and img_card["hasImg"] and img_card["imgW"] > 0)
              and all(c["dlHref"].startswith("/api/files/raw?path=")
                      and "inline=1" not in c["dlHref"] and c["dlAttr"] == c["name"]
                      for c in cards_info),
              str(img_card))

        page.evaluate("() => { const sc = document.querySelector('.content'); if (sc) sc.scrollTop = 0; }")
        page.wait_for_timeout(150)
        page.screenshot(path=str(SHOT_DIR / "desktop-1280x800-top-exchange.png"))
        page.evaluate("() => { const sc = document.querySelector('.content'); if (sc) sc.scrollTop = sc.scrollHeight; }")
        page.wait_for_timeout(150)
        page.screenshot(path=str(SHOT_DIR / "desktop-1280x800-light.png"))

        # 4. Preview modals: HTML (sandboxed + source toggle), PDF, Image, Audio, Markdown, CSV, JSON
        # HTML
        page.locator(".file-card:has-text('report.html')").click()
        page.wait_for_selector(".fprev iframe[sandbox='']", timeout=5000)
        page.wait_for_timeout(400)
        xss_ran = page.evaluate("() => Boolean(window.__htmlPreviewXss)")
        check("preview: HTML opens in sandboxed iframe with scripts blocked", not xss_ran)
        page.screenshot(path=str(SHOT_DIR / "desktop-1280x800-html-preview.png"))
        page.locator(".fprev button:has-text('Source')").click()
        page.wait_for_selector(".fprev__code", timeout=5000)
        src_txt = page.locator(".fprev__code").text_content() or ""
        check("preview: HTML Source toggle displays raw markup", "Quarterly Summary" in src_txt)
        page.keyboard.press("Escape")
        page.wait_for_selector(".fprev", state="detached", timeout=4000)

        # PDF
        page.locator(".file-card:has-text('brief.pdf')").click()
        page.wait_for_selector(".fprev iframe.fprev__frame--pdf", timeout=5000)
        page.wait_for_timeout(400)
        pdf_src = page.locator(".fprev iframe.fprev__frame--pdf").get_attribute("src") or ""
        check("preview: PDF opens in preview iframe with inline=1 and download",
              "brief.pdf" in pdf_src and "inline=1" in pdf_src
              and page.locator(".fprev a.fprev__dl[download='brief.pdf']").count() == 1,
              pdf_src)
        page.screenshot(path=str(SHOT_DIR / "desktop-1280x800-pdf-preview.png"))
        page.keyboard.press("Escape")

        # Image
        page.locator(".file-card:has-text('chart.png')").click()
        page.wait_for_selector(".fprev img.fprev__img", timeout=5000)
        page.wait_for_timeout(200)
        iw = page.evaluate("() => document.querySelector('.fprev img.fprev__img')?.naturalWidth || 0")
        check("preview: Image modal loads full image", iw == 320, str(iw))
        page.keyboard.press("Escape")

        # Audio
        page.locator(".file-card:has-text('tone.wav')").click()
        page.wait_for_selector(".fprev audio[controls]", timeout=5000)
        check("preview: Audio modal renders native player",
              page.locator(".fprev audio[controls][src*='tone.wav']").count() == 1)
        page.keyboard.press("Escape")

        # Markdown
        page.locator(".file-card:has-text('notes.md')").click()
        page.wait_for_selector(".fprev__md", timeout=5000)
        check("preview: Markdown modal renders headings, list, and hyperlinked URL",
              page.locator(".fprev__md h3:has-text('Release Notes')").count() == 1
              and page.locator(".fprev__md a[href='https://notes.example.test/v2']").count() == 1)
        page.keyboard.press("Escape")

        # CSV
        page.locator(".file-card:has-text('metrics.csv')").click()
        page.wait_for_selector(".fprev__table table.md__tbl", timeout=5000)
        check("preview: CSV modal renders table with linked cells",
              page.locator(".fprev__table tbody tr").count() == 2
              and page.locator(".fprev__table a[href='https://metrics.example.test/latency']").count() == 1)
        page.keyboard.press("Escape")

        # JSON
        page.locator(".file-card:has-text('config.json')").click()
        page.wait_for_selector(".fprev__code", timeout=5000)
        jtxt = page.locator(".fprev__code").text_content() or ""
        check("preview: JSON modal pretty-prints content", '\n  "service": "troubadour"' in jtxt, jtxt[:80])
        page.keyboard.press("Escape")

        csp_events = page.evaluate("() => window.__csp")
        check("csp: zero securitypolicyviolation events across all previews", csp_events == [], str(csp_events))
        ctx.close()

        # --- Responsive matrix: Tablet 768x1024 dark, Portrait Phone 375x812 light, Landscape Phone 812x375 dark ---
        for w, h, theme, shot, open_modal in [
            (768, 1024, "dark", "tablet-768x1024-dark.png", False),
            (375, 812, "light", "phone-portrait-375x812-light.png", False),
            (812, 375, "dark", "phone-landscape-812x375-dark.png", True),
        ]:
            c = browser.new_context(viewport={"width": w, "height": h}, service_workers="block")
            c.add_cookies([{"name": "tb_session", "value": env.new_cookie(), "url": env.base}])
            c.add_init_script(f"localStorage.setItem('tb-theme', '{theme}');")
            pg = c.new_page()
            pg.goto(env.base, wait_until="domcontentloaded")
            pg.wait_for_selector(".file-card", timeout=15000)
            pg.wait_for_timeout(400)
            sw = pg.evaluate("() => document.documentElement.scrollWidth")
            check(f"responsive [{w}x{h} {theme}]: zero horizontal overflow", sw <= w, f"sw={sw} w={w}")
            if open_modal:
                pg.locator(".file-card:has-text('report.html')").click()
                pg.wait_for_selector(".fprev iframe[sandbox='']", timeout=5000)
                pg.wait_for_timeout(300)
                box = pg.locator(".fprev__close").bounding_box()
                dl_box = pg.locator(".fprev__dl").bounding_box()
                check(f"responsive [{w}x{h} {theme}]: preview modal header controls unclipped",
                      bool(box and dl_box and box["x"] + box["width"] <= w + 1
                           and box["y"] + box["height"] <= h + 1),
                      f"close={box} dl={dl_box}")
            pg.screenshot(path=str(SHOT_DIR / shot))
            c.close()

        browser.close()


def main() -> int:
    env = Env(seed=seed).start()
    try:
        verify_api(env)
        verify_ui(env)
    finally:
        env.stop()
    failed = [n for n, ok, _ in RESULTS if not ok]
    print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
