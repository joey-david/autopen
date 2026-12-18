"""Unified macOS AppleScript JS connector for Safari and Brave Browser."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

DOM_JS_PATH = Path(__file__).with_name("dom.js")

APP_NAMES = {
    "safari": "Safari",
    "brave": "Brave Browser",
}


class BrowserError(RuntimeError):
    """Raised when communicating with Safari or Brave fails."""


def _run_osascript(script: str, args: list[str] | None = None, timeout: float = 20.0) -> str:
    cmd = ["osascript", "-"] + (args or [])
    proc = subprocess.run(
        cmd,
        input=script,
        text=True,
        capture_output=True,
        timeout=timeout,
        check=False,
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout).strip()
        raise BrowserError(err or f"osascript exited with status {proc.returncode}")
    return proc.stdout.rstrip("\r\n")


def running_browsers() -> list[str]:
    """Return which supported browsers are currently running."""
    out = _run_osascript(
        'tell application "System Events" to get name of every application process whose background only is false'
    )
    names = {p.strip() for p in out.split(",")}
    found = []
    for key, app in APP_NAMES.items():
        if app in names:
            found.append(key)
    return found


def detect_browser(requested: str = "auto") -> str:
    """Resolve 'auto', 'safari', or 'brave' to a concrete browser key."""
    req = requested.lower().strip()
    if req in APP_NAMES:
        return req
    if req != "auto":
        raise BrowserError(f"Unsupported browser {requested!r}; use 'auto', 'safari', or 'brave'.")

    front = _run_osascript(
        'tell application "System Events" to get name of first application process whose frontmost is true'
    ).strip()
    for key, app in APP_NAMES.items():
        if front == app:
            return key

    running = running_browsers()
    if len(running) == 1:
        return running[0]
    if "safari" in running:
        return "safari"
    if "brave" in running:
        return "brave"
    raise BrowserError("Neither Safari nor Brave Browser is running.")


def list_tabs(browser: str = "auto") -> list[dict[str, Any]]:
    """List open windows and tabs for the target browser."""
    b = detect_browser(browser)
    app = APP_NAMES[b]
    sep = "|||"
    if b == "safari":
        script = f"""
        tell application "{app}"
          set out to ""
          repeat with wi from 1 to count of windows
            repeat with ti from 1 to count of tabs of window wi
              set t to tab ti of window wi
              set u to ""
              try
                set u to URL of t
              end try
              set n to ""
              try
                set n to name of t
              end try
              set out to out & wi & "{sep}" & ti & "{sep}" & u & "{sep}" & n & linefeed
            end repeat
          end repeat
          return out
        end tell
        """
    else:
        script = f"""
        tell application "{app}"
          set out to ""
          repeat with wi from 1 to count of windows
            repeat with ti from 1 to count of tabs of window wi
              set t to tab ti of window wi
              set u to ""
              try
                set u to URL of t
              end try
              set n to ""
              try
                set n to title of t
              end try
              set out to out & wi & "{sep}" & ti & "{sep}" & u & "{sep}" & n & linefeed
            end repeat
          end repeat
          return out
        end tell
        """
    raw = _run_osascript(script)
    tabs: list[dict[str, Any]] = []
    for line in raw.splitlines():
        if not line.strip():
            continue
        parts = line.split(sep, 3)
        if len(parts) < 4:
            continue
        tabs.append(
            {
                "browser": b,
                "window": int(parts[0]),
                "tab": int(parts[1]),
                "url": parts[2],
                "title": parts[3],
            }
        )
    return tabs


def resolve_tab(browser: str, tab_spec: str | None) -> tuple[int, int] | None:
    """Resolve a tab spec ('w:t', integer tab index in front window, or URL/title substring) to (window, tab)."""
    if not tab_spec:
        return None
    spec = tab_spec.strip()
    if ":" in spec:
        w, t = spec.split(":", 1)
        if w.isdigit() and t.isdigit():
            return int(w), int(t)
    if spec.isdigit():
        return 1, int(spec)
    low = spec.lower()
    for item in list_tabs(browser):
        if low in item["url"].lower() or low in item["title"].lower():
            return item["window"], item["tab"]
    raise BrowserError(f"No {browser} tab matches {tab_spec!r}.")


def eval_js(browser: str, js_code: str, tab_spec: str | None = None, timeout: float = 20.0) -> str:
    """Execute JavaScript in the target Safari or Brave tab and return its string result."""
    b = detect_browser(browser)
    app = APP_NAMES[b]
    target = resolve_tab(b, tab_spec)

    if b == "safari":
        tab_ref = f"tab {target[1]} of window {target[0]}" if target else "current tab of front window"
        exec_line = f"return do JavaScript jsCode in {tab_ref}"
    else:
        tab_ref = f"tab {target[1]} of window {target[0]}" if target else "active tab of front window"
        exec_line = f"return execute {tab_ref} javascript jsCode"

    # Avoid macOS ARG_MAX limits for large payloads (e.g. base64 file attachments).
    tmp_path: str | None = None
    try:
        if len(js_code.encode("utf-8")) > 65536:
            fd, tmp_path = tempfile.mkstemp(prefix="autopen-", suffix=".js")
            try:
                os.chmod(tmp_path, 0o600)
            except OSError:
                pass
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(js_code)
            script = f"""
            on run argv
              set jsCode to read (POSIX file (item 1 of argv)) as «class utf8»
              tell application "{app}"
                {exec_line}
              end tell
            end run
            """
            return _run_osascript(script, [tmp_path], timeout=timeout)

        script = f"""
        on run argv
          set jsCode to item 1 of argv
          tell application "{app}"
            {exec_line}
          end tell
        end run
        """
        return _run_osascript(script, [js_code], timeout=timeout)
    except BrowserError as exc:
        msg = str(exc)
        if "Allow JavaScript from Apple Events" in msg or "Apple Events" in msg:
            hint = (
                "Safari: Develop -> Allow JavaScript from Apple Events"
                if b == "safari"
                else "Brave: View -> Developer -> Allow JavaScript from Apple Events"
            )
            raise BrowserError(f"{msg}\nEnable JS from Apple Events ({hint}).") from exc
        raise
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def ensure_injected(browser: str, tab_spec: str | None = None) -> None:
    """Inject dom.js into the target tab if not already present."""
    present = eval_js(browser, "window.__autopen && window.__autopen.version === 3 ? '1' : '0'", tab_spec)
    if present.strip() == "1":
        return
    dom_js = DOM_JS_PATH.read_text(encoding="utf-8")
    eval_js(browser, dom_js, tab_spec)


def call_dom_sync(browser: str, expr: str, tab_spec: str | None = None) -> Any:
    """Inject dom.js if needed and call a synchronous expression returning JSON."""
    ensure_injected(browser, tab_spec)
    raw = eval_js(browser, f"JSON.stringify({expr})", tab_spec)
    if not raw or raw == "missing value":
        raise BrowserError(f"Browser returned empty result for {expr}")
    return json.loads(raw)


def call_dom_async(
    browser: str,
    promise_expr: str,
    tab_spec: str | None = None,
    timeout: float = 12.0,
) -> Any:
    """Run an async JS expression in the page and poll a per-call slot until completion."""
    ensure_injected(browser, tab_spec)
    slot = f"__ap_{uuid.uuid4().hex[:12]}"
    launcher = (
        f"window[{json.dumps(slot)}] = {{done: false}};"
        f"(async () => {{"
        f"  try {{"
        f"    const v = await ({promise_expr});"
        f"    window[{json.dumps(slot)}] = {{done: true, ok: true, value: v}};"
        f"  }} catch (e) {{"
        f"    window[{json.dumps(slot)}] = {{done: true, ok: false, error: String(e && e.stack || e)}};"
        f"  }}"
        f"}})(); 'started';"
    )
    eval_js(browser, launcher, tab_spec)

    poll_js = (
        f"(() => {{"
        f"  const s = window[{json.dumps(slot)}];"
        f"  if (!s) return JSON.stringify({{done: true, ok: false, error: 'page navigated during async call'}});"
        f"  if (!s.done) return '';"
        f"  delete window[{json.dumps(slot)}];"
        f"  return JSON.stringify(s);"
        f"}})()"
    )
    deadline = time.monotonic() + timeout
    time.sleep(0.18)
    while time.monotonic() < deadline:
        raw = eval_js(browser, poll_js, tab_spec)
        if raw and raw != "missing value":
            payload = json.loads(raw)
            if not payload.get("ok"):
                raise BrowserError(payload.get("error") or "Async DOM call failed")
            return payload.get("value")
        time.sleep(0.12)
    raise BrowserError(f"Timed out after {timeout}s waiting for async DOM call.")


def open_url(browser: str, url: str, wait_load: float = 8.0, background: bool = False) -> dict[str, Any]:
    """Open URL in a new tab in Safari or Brave and wait for load completion."""
    b = detect_browser(browser)
    app = APP_NAMES[b]
    if b == "safari":
        activate_tab = "" if background else "set current tab to newTab"
        script = f"""
        on run argv
          set targetURL to item 1 of argv
          tell application "{app}"
            if (count of windows) = 0 then
              make new document with properties {{URL:targetURL}}
              return "1:1"
            else
              tell front window
                set newTab to make new tab with properties {{URL:targetURL}}
                {activate_tab}
                return "1:" & (index of newTab)
              end tell
            end if
          end tell
        end run
        """
    else:
        script = f"""
        on run argv
          set targetURL to item 1 of argv
          tell application "{app}"
            if (count of windows) = 0 then
              set w to make new window
              set URL of active tab of w to targetURL
              return "1:1"
            else
              tell front window
                set newTab to make new tab with properties {{URL:targetURL}}
                return "1:" & (count of tabs)
              end tell
            end if
          end tell
        end run
        """
    tab_id = _run_osascript(script, [url]).strip()
    deadline = time.monotonic() + wait_load
    time.sleep(0.4)
    while time.monotonic() < deadline:
        try:
            state = eval_js(b, "document.readyState + '|' + location.href", tab_id)
            if state.startswith("complete|") and not state.endswith("about:blank"):
                break
        except BrowserError:
            pass
        time.sleep(0.25)
    return {"browser": b, "tab": tab_id, "url": url}


def close_tab(browser: str, tab_spec: str) -> bool:
    """Close a specific tab."""
    b = detect_browser(browser)
    app = APP_NAMES[b]
    target = resolve_tab(b, tab_spec)
    if not target:
        return False
    w, t = target
    _run_osascript(f'tell application "{app}" to close tab {t} of window {w}')
    return True
