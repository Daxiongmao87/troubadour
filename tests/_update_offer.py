"""Browser regression for a stale server offer after a rejected install."""


def revisit_system(page, base):
    """Leave the previous panel before checking a newly fetched offer."""
    page.goto(f"{base}/#chat", wait_until="domcontentloaded")
    page.wait_for_selector(".composer__ta")
    page.goto(f"{base}/#settings/system", wait_until="domcontentloaded")
    page.wait_for_selector(".sys-update__versions", timeout=8000)


def check_withdrawal(context, page, base, latest, check):
    from playwright.sync_api import TimeoutError

    # Exercise Settings without ever requesting a real installation.
    rejected = False

    def status(route):
        payload = route.fetch().json()
        payload["compatibility"]["supported"] = True
        payload["update_available"] = not rejected
        route.fulfill(json=payload)

    def reject(route):
        nonlocal rejected
        rejected = True
        route.fulfill(status=400, json={"detail": "Could not confirm the latest release. Try again."})

    def recover(route):
        nonlocal rejected
        rejected = False
        status(route)

    context.route("**/api/system/updates", status)
    context.route("**/api/system/updates/apply", reject)
    context.route("**/api/system/updates/check", recover)
    revisit_system(page, base)
    install = page.get_by_role("button", name="Update server", exact=True)
    install.click(timeout=8000)
    page.get_by_role("button", name=f"Update to v{latest}").click()
    page.locator(".toast--error").filter(has_text="Could not confirm").wait_for(timeout=5000)
    try:
        install.wait_for(state="hidden", timeout=5000)
    except TimeoutError:
        check("a rejected update removes the stale install action", False)
        return
    check("a rejected update removes the stale install action", rejected)
    page.locator(".sys-update__check").click()
    install.wait_for(timeout=5000)
    check("a successful manual check restores the offer", not rejected and install.is_enabled())
