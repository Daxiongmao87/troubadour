"""Geometry and hit-testing for the shell navigation accessibility edge."""

from journey_kit import wait_sel


def check_tab_targets(ctx, expected_count):
    mobile = ctx.vp == "m"
    minimum = 44 if mobile else 24
    measurements = {}
    ok = True
    for dark in (False, True):
        theme = "dark" if dark else "light"
        pg = ctx.page(dark=dark)
        wait_sel(pg, ".composer__send")
        pg.wait_for_function("dark => document.documentElement.classList.contains('dark') === dark",
                             arg=dark)
        m = pg.evaluate("""() => {
          const tabs = [...document.querySelectorAll('.header__tabs .tab')];
          const box = el => el.getBoundingClientRect();
          const inside = (tab, y) =>
            document.elementFromPoint(box(tab).left + box(tab).width / 2, y)
              ?.closest('.tab') === tab;
          return {count: tabs.length, send: box(document.querySelector('.composer__send')).height,
            w: Math.min(...tabs.map(t => box(t).width)),
            h: Math.min(...tabs.map(t => box(t).height)),
            edges: tabs.every(t => inside(t, box(t).top + 1) &&
                                  inside(t, box(t).bottom - 1))};
        }""")
        ctx.shot(pg, theme)
        ok = ok and m["count"] == expected_count and min(m["w"], m["h"]) >= minimum
        if mobile:
            # Tap near the inside edge of the button, not on its icon or label.
            feed = pg.locator(".header__tabs .tab[data-tab=feed]")
            box = feed.bounding_box()
            pg.touchscreen.tap(box["x"] + box["width"] / 2, box["y"] + box["height"] - 2)
            feed.and_(pg.locator(".is-active")).wait_for(timeout=5000)
            ok = ok and m["edges"] and m["send"] >= 40
        measurements[theme] = [round(m["w"], 1), round(m["h"], 1), m["edges"]]
    return ok, f"min width, height, hit edges: {measurements}"
