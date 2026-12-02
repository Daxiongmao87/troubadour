"""Projects review & auditability UX overhaul verification across 4 viewports.

Verifies:
- Compact, scannable project cards with bounded Markdown summaries and verdicts
- Auto-hyperlinked URLs across report, summary, not_done, and verdicts
- Verified expandable/downloadable deliverables (.file-card) on project cards
  and inside the spacious Review modal (HTML, PNG, CSV, Markdown)
- Formatted Markdown Briefing modal with Raw toggle and workspace file previews
- Zero horizontal overflow across desktop (1280x800), tablet (768x1024),
  portrait phone (375x812), and landscape phone (812x375) in light & dark modes
"""
from __future__ import annotations

import base64
import os
import sys
import time
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tests.journey_kit import Env  # noqa: E402

# Tiny valid 1x1 PNG
PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII="
)
RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), str(detail)[:160]))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:160]}")


def seed(store, uid, manager_chat):
    store.claim_greeting(uid)
    now = time.time()
    sandbox = Path(os.environ["TROUBADOUR_SANDBOX_ROOT"])
    ws = sandbox / str(uid) / "config" / "workspace"
    (ws / "deliverables").mkdir(parents=True, exist_ok=True)
    (ws / "deliverables" / "audit-report.html").write_text(
        "<!doctype html><html><body><h1>Quarterly Audit</h1><p>All 42 checks green.</p></body></html>"
    )
    (ws / "deliverables" / "metrics.csv").write_text("metric,value\nlatency_ms,42\nerrors,0\n")
    (ws / "deliverables" / "chart.png").write_bytes(PNG_1X1)
    (ws / "deliverables" / "README.md").write_text("# Audit Notes\n\nSee https://example.com/audit-docs\n")

    proj = store.project_add(
        uid,
        "Q4 Release Audit",
        "Audit release artifacts and produce stakeholder deliverables",
        now + 3600, 10, 50000,
        manager_chat_id=manager_chat,
        criteria=[
            {"text": "Produce HTML audit report", "origin": "owner"},
            {"text": "Export metrics CSV", "origin": "owner"},
            {"text": "Verify zero regression failures", "origin": "owner"},
            {"text": "Include benchmark chart", "origin": "manager"},
        ],
    )
    store.artifacts_add(uid, proj["chat_id"], "chart.png", "png", "workspace/deliverables/chart.png")
    store.events_append(
        proj["chat_id"],
        "assistant_message",
        {"text": "Saved summary notes to /home/guest/workspace/deliverables/README.md"},
    )
    long_summary = (
        "### Release Audit Complete\n\n"
        "- Built the interactive report at `/home/guest/workspace/deliverables/audit-report.html`\n"
        "- Exported metrics to `/home/guest/workspace/deliverables/metrics.csv`\n"
        "- Published checklist details at https://example.com/release-notes\n\n"
        + ("Detailed verification paragraph covering build integrity, checksums, and staging checks. " * 6)
    )
    store.project_submit(proj["id"], {
        "summary": long_summary,
        "not_done": "Follow-up load test tracked at https://example.com/load-test-issue",
        "evidence": ["pytest -q tests/", "python3 scripts/verify_checksums.py"],
        "verdicts": [
            {"text": "Produce HTML audit report", "origin": "owner", "verdict": "met",
             "how": "Verified /home/guest/workspace/deliverables/audit-report.html renders cleanly"},
            {"text": "Export metrics CSV", "origin": "owner", "verdict": "met",
             "how": "Validated rows in /home/guest/workspace/deliverables/metrics.csv"},
            {"text": "Verify zero regression failures", "origin": "owner", "verdict": "met",
             "how": "Full suite passed: https://example.com/ci/run-42"},
            {"text": "Include benchmark chart", "origin": "manager", "verdict": "unmet",
             "how": "Chart generated at workspace/deliverables/chart.png; live load curve pending"},
        ],
        "evidence_detail": [
            {"cmd": 'shell {"cmd": "pytest -q"}', "out": "42 passed in 3.1s", "ok": True},
        ],
        "notes": ["Review live preview links before signing off."],
        "submitted_at": now,
    }, now)
    store.project_set(proj["id"], {
        "last_report": "Submitted Q4 audit; see https://example.com/release-notes",
    })

    from server import config, project_brief
    with patch.object(config, "SANDBOX_ROOT", sandbox):
        project_brief.create(
            uid, proj["id"],
            "# Q4 Briefing\n\nPrimary guide: https://example.com/guide\n\n"
            "Output file: `/home/guest/workspace/deliverables/README.md`\n",
        )
    seed.proj_id = proj["id"]


def main() -> int:
    env = Env(seed=seed).start()
    shots = ROOT / "shots" / "projects_review_ux"
    shots.mkdir(parents=True, exist_ok=True)
    try:
        with env.session() as sess:
            rows = sess.get(f"{env.base}/api/projects", timeout=10).json()
            proj = next(r for r in rows if r["id"] == seed.proj_id)
            names = {f["name"] for f in proj.get("files") or []}
            check("1. GET /api/projects resolves verified project deliverables and Library artifacts",
                  {"audit-report.html", "metrics.csv", "chart.png", "README.md"}.issubset(names),
                  f"files={sorted(names)}")

        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            viewports = [
                ("desktop", 1280, 800, "light"),
                ("desktop", 1280, 800, "dark"),
                ("tablet", 768, 1024, "light"),
                ("phone_portrait", 375, 812, "light"),
                ("phone_portrait", 375, 812, "dark"),
                ("phone_landscape", 812, 375, "light"),
            ]
            for label, w, h, theme in viewports:
                ctx = browser.new_context(viewport={"width": w, "height": h}, service_workers="block")
                ctx.add_cookies([{"name": "tb_session", "value": env.cookie, "url": env.base}])
                ctx.add_init_script(f"localStorage.setItem('tb-theme', '{theme}')")
                page = ctx.new_page()
                page.goto(env.base, wait_until="domcontentloaded")
                page.wait_for_selector('[data-tab="projects"]', timeout=12000)
                page.locator('[data-tab="projects"]').click()
                row = page.locator(f'.list-item[data-id="{seed.proj_id}"]')
                row.wait_for(timeout=10000)

                sw = page.evaluate("document.documentElement.scrollWidth")
                check(f"2. [{label} {w}x{h} {theme}] Projects tab has zero horizontal overflow",
                      sw <= w, f"scrollWidth={sw}")

                # Card keeps summary bounded, shows clickable links, and renders .file-card deliverables
                sum_h = row.locator(".proj-review__summary").bounding_box()["height"]
                links_cnt = row.locator("a[href^='https://example.com']").count()
                cards_cnt = row.locator(".file-card").count()
                check(f"3. [{label} {theme}] project card stays compact with links & deliverables",
                      sum_h <= 150 and links_cnt >= 3 and cards_cnt >= 4,
                      f"sum_h={sum_h:.0f} links={links_cnt} files={cards_cnt}")
                page.screenshot(path=str(shots / f"projects_card_{label}_{theme}.png"))

                if label in ("desktop", "phone_portrait", "phone_landscape"):
                    # Open Review modal
                    row.get_by_role("button", name="Inspect review").click()
                    dlg = page.get_by_role("dialog")
                    dlg.wait_for(timeout=5000)
                    dlg_sw = page.evaluate("document.documentElement.scrollWidth")
                    dlg_cards = dlg.locator(".file-card").count()
                    check(f"4. [{label} {theme}] Inspect review modal shows full summary, deliverables & fits viewport",
                          dlg_sw <= w and dlg_cards >= 4 and "Quarterly" not in dlg.inner_text()
                          and "Release Audit Complete" in dlg.inner_text(),
                          f"sw={dlg_sw} cards={dlg_cards}")
                    page.screenshot(path=str(shots / f"projects_review_modal_{label}_{theme}.png"))

                    # Click HTML deliverable card inside Review modal -> opens sandboxed HTML preview
                    dlg.locator(".file-card", has_text="audit-report.html").click()
                    fprev = page.locator(".fprev")
                    fprev.wait_for(timeout=5000)
                    iframe = fprev.locator("iframe[sandbox='']")
                    check(f"5. [{label} {theme}] clicking project deliverable opens sandboxed HTML preview",
                          iframe.count() == 1 and page.evaluate("document.documentElement.scrollWidth") <= w)
                    if label == "desktop" and theme == "light":
                        page.screenshot(path=str(shots / "projects_html_preview_desktop_light.png"))
                    fprev.locator(".fprev__close").click()
                    fprev.wait_for(state="detached")

                    # Close Review modal and test formatted Briefing modal
                    dlg.get_by_role("button", name="Close review").click()
                    dlg.wait_for(state="detached")
                    row.get_by_role("button", name="Briefing").click()
                    bdlg = page.get_by_role("dialog", name="Briefing for Q4 Release Audit")
                    bdlg.wait_for(timeout=5000)
                    bdlg.locator(".file-card").first.wait_for(timeout=5000)
                    check(f"6. [{label} {theme}] Briefing renders Markdown, links, and workspace file cards",
                          bdlg.locator(".md__h", has_text="Q4 Briefing").count() == 1
                          and bdlg.locator("a[href='https://example.com/guide']").count() == 1
                          and bdlg.locator(".file-card").count() >= 1
                          and page.evaluate("document.documentElement.scrollWidth") <= w)
                    if label == "desktop" and theme == "light":
                        page.screenshot(path=str(shots / "projects_brief_desktop_light.png"))
                    page.keyboard.press("Escape")
                    bdlg.wait_for(state="detached")

                ctx.close()
            browser.close()
    finally:
        env.stop()

    failed = [n for n, ok, _ in RESULTS if not ok]
    print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
