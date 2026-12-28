"""#364: friendly Reasoning choices keep the saved API values."""
from journey_kit import Env
from playwright.sync_api import sync_playwright


OPTIONS = [("Hidden", "off"), ("Collapsed", "collapsed"), ("Expanded", "expanded")]


def check_options(control):
    control.wait_for()
    pairs = control.locator("option").evaluate_all(
        "(options) => options.map(o => [o.label, o.value])")
    assert pairs == [list(pair) for pair in OPTIONS], pairs


env = Env(seed=lambda store, uid, chat: store.claim_greeting(uid)).start()
try:
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        ctx = browser.new_context(service_workers="block")
        ctx.add_cookies([{"name": "tb_session", "value": env.cookie, "url": env.base}])
        page = ctx.new_page()
        page.goto(env.base)
        chat = page.get_by_label("Reasoning", exact=True)
        setting = page.get_by_label("Show reasoning", exact=True)
        api = f"{env.base}/api/settings"

        def saved(response):
            return response.url == api and response.request.method == "PUT"

        check_options(chat)
        assert chat.input_value() == "collapsed"
        for label, value in OPTIONS:
            with page.expect_response(saved) as observed:
                chat.select_option(label=label)
            assert observed.value.ok
            assert observed.value.request.post_data_json == {"show_reasoning": value}
            assert page.request.get(api).json()["show_reasoning"] == value
        print("PASS chat displayed labels save the same three raw values")

        page.locator(".nav__item:has-text('Settings'), button:has-text('Settings')").first.click()
        check_options(setting)
        assert setting.input_value() == "expanded"
        for label, value in reversed(OPTIONS):
            setting.select_option(label=label)
            with page.expect_response(saved) as observed:
                page.locator(".settings-group .settings-save").first.click()
            assert observed.value.ok
            assert observed.value.request.post_data_json["show_reasoning"] == value
            assert page.request.get(api).json()["show_reasoning"] == value
        print("PASS Settings displayed labels save the same three raw values")
        page.reload(wait_until="networkidle")
        page.locator(".tab[data-tab=chat]").click()
        check_options(chat)
        assert chat.input_value() == "off"
        assert chat.locator("option:checked").inner_text() == "Hidden"
        print("PASS the last setting survives reload and appears in chat")
        browser.close()
finally:
    env.stop()
