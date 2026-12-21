"""J01: a late invite check must not replace a form someone is using."""
from pathlib import Path
import sys

from playwright.sync_api import sync_playwright

WEB = Path(__file__).resolve().parents[1] / "web"


def exercise(browser, width, theme):
    """Serve real web assets with controlled policy and sign-in responses."""
    pending = []
    results = []
    page = browser.new_page(viewport={"width": width, "height": 812 if width == 375 else 800},
                            service_workers="block", reduced_motion="reduce")
    page.add_init_script(f"localStorage.setItem('tb-theme', '{theme}')")

    def serve(route):
        path = route.request.url.split("test/")[1].split("?")[0]
        if path == "api/auth/registration" or path == "api/login":
            pending.append(route)
        elif path.startswith("api/"):
            route.fulfill(status=401, json={"detail": "not signed in"})
        else:
            route.fulfill(path=WEB / (path or "index.html"))

    def check(name, ok):
        results.append(ok)
        print("PASS" if ok else "FAIL", width, theme, name)

    def capture(name):
        folder = WEB.parent / "shots" / "auth"
        page.screenshot(path=folder / f"{width}-{theme}-{name}.png")

    page.route("**/*", serve)
    with page.expect_request("**/api/auth/registration*"):
        page.goto("https://app.test/#invite=abcdefgh")
    email = page.locator("#auth-email")
    password = page.locator("#auth-pass")
    email.fill("person@example.org")
    password.fill("example-password")
    capture("register")
    pending.pop().fulfill(json={"mode": "invite-owner", "invite_valid": True,
                                "invite_label": "Team" * 20})
    page.get_by_text("You were invited", exact=False).wait_for()
    capture("invite")
    check("invite preserves credentials and focus",
          email.input_value() == "person@example.org"
          and password.input_value() == "example-password"
          and password.evaluate("e => e === document.activeElement"))
    check("password hint associated", "At least 6" in password.evaluate(
        "e => document.getElementById(e.getAttribute('aria-describedby'))?.textContent || ''"))
    check("notice fits", page.locator(".auth").evaluate(
        "e => e.scrollWidth <= e.clientWidth && "
        "e.querySelector('.auth__error').scrollWidth <= e.querySelector('.auth__error').clientWidth"))
    toggle = page.locator(".auth__toggle button")
    check("touch targets", page.locator(".auth input, .auth button").evaluate_all(
        "els => els.every(e => e.offsetHeight >= 44)"))
    toggle.click()
    capture("login")
    email.fill("person@example.org")
    password.fill("wrong-password")
    with page.expect_request("**/api/login"):
        password.press("Enter")
    capture("busy")
    submit = page.locator("button[type=submit]")
    check("pending action is clear and mode stable",
          toggle.is_disabled() and submit.is_disabled() and "Signing in" in submit.inner_text())
    pending.pop().fulfill(status=401, json={"detail": "invalid email or password"})
    page.get_by_role("alert").wait_for()
    capture("retry")
    check("can retry with keyboard", submit.is_enabled() and toggle.is_enabled()
          and password.evaluate("e => e === document.activeElement")
          and "invalid email or password" in page.get_by_role("alert").inner_text())
    page.close()
    return all(results)


if __name__ == "__main__":
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        passed = [exercise(browser, w, t) for w in (375, 1280) for t in ("light", "dark")]
        browser.close()
        sys.exit(0 if all(passed) else 1)
