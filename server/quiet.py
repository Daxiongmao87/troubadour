"""Quiet-window arithmetic: one home for the clock's silence (gh #67).

The nightly pass and the heartbeat both need the same two answers --
is *now* inside the account's quiet window, and when does that window
end -- and the wrap across midnight is exactly the part that drifts
when it is copied. A window whose hours are unparseable or equal is
off, never an error: a bad stored value must not silence or
un-silence delivery unpredictably, and Settings validates on write
anyway.

"""
import json
import time


def _hhmm(value):
    """Minutes since local midnight for "HH:MM", or None."""
    try:
        hours, minutes = str(value).split(":")
        hours, minutes = int(hours), int(minutes)
    except ValueError:
        return None
    if 0 <= hours < 24 and 0 <= minutes < 60:
        return hours * 60 + minutes
    return None


def _window(settings):
    """(start, end) in minutes since local midnight, or None when the
    window is off. Accepts the stored JSON string or a parsed dict."""
    hours = (settings or {}).get("quiet_hours")
    if isinstance(hours, str):
        try:
            hours = json.loads(hours)
        except ValueError:
            return None
    if not isinstance(hours, dict) or not hours.get("on"):
        return None
    start, end = _hhmm(hours.get("start")), _hhmm(hours.get("end"))
    if start is None or end is None or start == end:
        return None
    return (start, end)


def _minutes_of_day(now):
    local = time.localtime(now)
    return local.tm_hour * 60 + local.tm_min


def within(settings, now):
    """True when *now* falls inside the account's quiet window.

    A start later than the end means the window wraps midnight: it
    holds from start tonight up to end tomorrow.
    """
    window = _window(settings)
    if window is None:
        return False
    start, end = window
    minutes = _minutes_of_day(now)
    if start < end:
        return start <= minutes < end
    return minutes >= start or minutes < end


def window_end(settings, now):
    """The epoch second the window containing *now* closes.

    None when *now* is not inside a window -- callers gate on
    :func:`within` first; returning None anyway keeps a stale stamp
    impossible. The next day's date goes through ``mktime`` so the
    calendar (and DST) decides the day's length, not a 86400 guess.
    """
    window = _window(settings)
    if window is None or not within(settings, now):
        return None
    _, end = window
    local = time.localtime(now)
    today_end = time.mktime((local.tm_year, local.tm_mon, local.tm_mday,
                             end // 60, end % 60, 0, 0, 0, -1))
    if today_end > now:
        return today_end
    return time.mktime((local.tm_year, local.tm_mon, local.tm_mday + 1,
                        end // 60, end % 60, 0, 0, 0, -1))
