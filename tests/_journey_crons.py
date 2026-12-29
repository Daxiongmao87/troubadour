"""Browser steps for the J07 scheduled task journeys."""
import time

from journey_kit import wait_sel


def settings(ctx):
    page = ctx.page()
    wait_sel(page, ".composer__ta")
    page.evaluate("nav('settings')")
    return page


def bad_schedule(ctx):
    with ctx.env.session() as session:
        url = ctx.env.base + "/api/crons"
        before = session.get(url, timeout=10).json()
        page = settings(ctx)
        page.click("#cron-add")
        card = page.locator(".modal__card")
        card.get_by_label("Prompt").fill("Invalid task")
        card.get_by_label("Every", exact=False).fill("not a time")
        card.get_by_text("Save", exact=True).click()
        error = card.locator(".field__error")
        error.wait_for()
        message = error.inner_text()
        ctx.shot(page)
        after = session.get(url, timeout=10).json()
        return isinstance(before, list) and before == after and "seconds or HH:MM" in message, message


def task(ctx, session):
    prompt = f"{ctx.edge_id} {ctx.vp}"
    url = ctx.env.base + "/api/crons"
    response = session.post(url, json={"prompt": prompt, "cron": "3600"}, timeout=10)
    response.raise_for_status()
    page = settings(ctx)
    row = page.locator(".cron-row").filter(has_text=prompt)
    return page, row, f"{url}/{response.json()['id']}"


def run_now(ctx):
    with ctx.env.session() as session:
        page, row, url = task(ctx, session)
        with page.expect_response(url + "/run") as request:
            row.get_by_text("Run now").click()
        if not request.value.ok:
            return False, f"Run now returned {request.value.status}"
        deadline = time.monotonic() + 20
        while True:
            items = session.get(url + "/runs", timeout=10).json()["items"]
            if items and items[0]["status"] != "running":
                break
            if time.monotonic() >= deadline:
                return False, "manual run did not finish"
            page.wait_for_timeout(200)
        history = row.locator("xpath=following-sibling::*[1][contains(@class,'cron-history')]")
        history.locator("summary").click()
        result = history.locator(".cron-history__row").first
        result.scroll_into_view_if_needed()
        text = result.inner_text()
        ctx.shot(page)
        ok = len(items) == 1 and items[0]["status"] == "ok" and items[0]["triggered_by"] == "manual"
        return ok and text.startswith("ok · manual ·"), text


def pause_resume(ctx):
    with ctx.env.session() as session:
        page, row, url = task(ctx, session)
        toggle = row.get_by_role("checkbox")
        for active in (False, True):
            with page.expect_response(lambda r: r.url == url and r.request.method == "PUT") as saved:
                toggle.set_checked(active)
            if not saved.value.ok:
                return False, f"toggle returned {saved.value.status}"
            page.reload()
            sub = row.locator(".g__sub")
            sub.scroll_into_view_if_needed()
            text = sub.inner_text()
            ctx.shot(page, "resumed" if active else "paused")
            tasks = session.get(ctx.env.base + "/api/crons", timeout=10).json()
            current, = [t for t in tasks if url.endswith(f"/{t['id']}")]
            if not (toggle.is_checked() == active == bool(current["active"])
                    and (" · next " in text) == active == bool(sub.get_attribute("title"))
                    and (" · paused" in text) != active):
                return False, f"expected active={active} after reload, saw {text}"
        return True, "pause and resume persisted, next run hidden only while paused"
