"""Shared browser helpers for the pixel suites.

``new_chat`` exists because of a race that bit three suites: clicking "New chat" starts an
async request, and the page that was already showing a composer keeps showing it until the
reply arrives. Waiting for "a composer" after the click therefore proves nothing; on a loaded
machine the suite went on to type into (or read ids from) the OLD chat, which the new chat's
redraw then wiped. The new chat is current only when ``state.chatId`` has moved.
"""
from __future__ import annotations


def new_chat(page, timeout: int = 30000) -> int:
    """Click New chat and wait until the new chat is the current one; return its id."""
    before = page.evaluate("state.chatId")
    page.locator("button:has-text('New chat'), .newchat, .sidebar__new").first.click()
    page.wait_for_function("(b) => state.chatId && state.chatId !== b", arg=before,
                           timeout=timeout)
    page.wait_for_selector(".composer__ta", timeout=timeout)
    return page.evaluate("state.chatId")
