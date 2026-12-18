"""Fast web form scanner, semantic answer retriever, and batch filler for Safari and Brave."""

from __future__ import annotations

import argparse
import base64
import json
import mimetypes
import sys
import time
from pathlib import Path
from typing import Any

import yaml

from . import browser as br
from .store import FormStore, is_sensitive_field


def _out(payload: Any) -> int:
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def _add_browser_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--browser",
        "-b",
        default="auto",
        choices=["auto", "safari", "brave"],
        help="Target browser (default: auto)",
    )
    parser.add_argument(
        "--tab",
        "-t",
        default=None,
        help="Target tab ('window:tab', tab index in front window, or URL/title substring)",
    )


def cmd_scan(args: argparse.Namespace) -> int:
    b = br.detect_browser(args.browser)
    snap = br.call_dom_sync(
        b,
        f"window.__autopen.scan({json.dumps(bool(args.include_hidden))})",
        args.tab,
    )
    snap["browser"] = b
    return _out(snap)


def cmd_plan(args: argparse.Namespace) -> int:
    b = br.detect_browser(args.browser)
    snap = br.call_dom_sync(b, "window.__autopen.scan(false)", args.tab)
    store = FormStore(args.data_dir)
    try:
        planned = store.match_fields(snap["fields"], domain=snap.get("domain", ""), top_k=args.top)
    finally:
        store.close()
    summary = {
        "total": len(planned),
        "suggested": sum(1 for f in planned if f.get("suggestion")),
        "already_filled": sum(1 for f in planned if (f.get("current_value") or "").strip()),
        "sensitive": sum(1 for f in planned if f.get("sensitive")),
    }
    return _out(
        {
            "browser": b,
            "url": snap["url"],
            "domain": snap["domain"],
            "title": snap["title"],
            "summary": summary,
            "fields": planned,
            "buttons": snap["buttons"],
        }
    )


def _load_fill_mapping(args: argparse.Namespace) -> dict[str, Any]:
    mapping: dict[str, Any] = {}
    if args.file:
        mapping.update(json.loads(Path(args.file).read_text(encoding="utf-8")))
    if args.json:
        mapping.update(json.loads(args.json))
    if not args.file and not args.json and not args.auto and not sys.stdin.isatty():
        raw = sys.stdin.read().strip()
        if raw:
            mapping.update(json.loads(raw))
    return mapping


def _wait_after_click(browser: str, tab: str | None, old_url: str, old_count: int, wait_s: float) -> dict[str, Any]:
    """Wait briefly for full-page navigation or SPA step transition, then return fresh scan."""
    deadline = time.monotonic() + wait_s
    time.sleep(0.35)
    while time.monotonic() < deadline:
        try:
            state = br.eval_js(browser, "document.readyState + '|' + location.href", tab)
            if state.startswith("complete|"):
                new_url = state.split("|", 1)[1]
                if new_url != old_url:
                    break
                # Check if DOM changed in-place (e.g. Google Forms multi-section step)
                present = br.eval_js(browser, "window.__autopen ? '1' : '0'", tab)
                if present.strip() != "1":
                    break
                cur_snap = br.call_dom_sync(browser, "window.__autopen.scan(false)", tab)
                if len(cur_snap["fields"]) != old_count:
                    return cur_snap
        except br.BrowserError:
            pass
        time.sleep(0.25)
    return br.call_dom_sync(browser, "window.__autopen.scan(false)", tab)


def cmd_fill(args: argparse.Namespace) -> int:
    b = br.detect_browser(args.browser)
    explicit_map = _load_fill_mapping(args)
    mapping: dict[str, Any] = {}

    skipped_filled: list[dict[str, Any]] = []
    if args.auto:
        snap = br.call_dom_sync(b, "window.__autopen.scan(false)", args.tab)
        store = FormStore(args.data_dir)
        try:
            planned = store.match_fields(snap["fields"], domain=snap.get("domain", ""), top_k=1)
        finally:
            store.close()
        for f in planned:
            if f["sensitive"]:
                continue
            sug = f.get("suggestion")
            if not args.overwrite and (f.get("current_value") or "").strip():
                if sug and sug["confidence"] >= args.min_conf and f["id"] not in explicit_map:
                    skipped_filled.append(
                        {
                            "id": f["id"],
                            "label": f["label"],
                            "current_value": f["current_value"],
                            "suggested": sug["value"],
                        }
                    )
                continue
            if sug and sug["confidence"] >= args.min_conf:
                mapping[f["id"]] = sug["value"]

    # Explicit overrides always win.
    mapping.update(explicit_map)

    if not mapping:
        result: dict[str, Any] = {
            "browser": b,
            "url": br.eval_js(b, "location.href", args.tab),
            "filled_count": 0,
            "failed_count": 0,
            "filled": [],
            "failed": [],
            "page_errors": [],
            "newly_visible": [],
            "note": "nothing to fill",
        }
    else:
        result = br.call_dom_async(
            b,
            f"window.__autopen.fillBatch({json.dumps(mapping, ensure_ascii=False)}, {int(args.retries)})",
            args.tab,
        )
        result["browser"] = b
    if skipped_filled:
        result["skipped_already_filled"] = skipped_filled

    # Optional follow-up button press if fill succeeded cleanly.
    if (args.next or args.submit) and result.get("failed_count", 0) == 0:
        target = "submit" if args.submit else "next"
        old_url = result.get("url", "")
        old_snap = br.call_dom_sync(b, "window.__autopen.scan(false)", args.tab)
        click_res = br.call_dom_sync(
            b,
            f"window.__autopen.clickButton({json.dumps(target)}, {json.dumps(bool(args.confirm_submit))})",
            args.tab,
        )
        result["click"] = click_res
        if click_res.get("ok"):
            result["after_click"] = _wait_after_click(b, args.tab, old_url, len(old_snap["fields"]), 3.0)

    return _out(result)


MAX_ATTACH_BYTES = 25 * 1024 * 1024


def _encode_files(paths: list[str]) -> dict[str, Any]:
    encoded = []
    for raw in paths:
        p = Path(raw).expanduser().resolve()
        if not p.is_file():
            raise br.BrowserError(f"File not found: {raw}")
        size = p.stat().st_size
        if size > MAX_ATTACH_BYTES:
            raise br.BrowserError(f"File too large ({size} bytes > {MAX_ATTACH_BYTES}): {p.name}")
        mime, _ = mimetypes.guess_type(p.name)
        encoded.append(
            {
                "name": p.name,
                "mime": mime or "application/octet-stream",
                "b64": base64.b64encode(p.read_bytes()).decode("ascii"),
            }
        )
    return {"__autopen_files__": encoded}


def cmd_attach(args: argparse.Namespace) -> int:
    b = br.detect_browser(args.browser)
    snap = br.call_dom_sync(b, "window.__autopen.scan(false)", args.tab)
    target_id = args.field_id
    if target_id == "auto":
        file_fields = [f for f in snap["fields"] if f.get("type") == "file"]
        if not file_fields:
            raise br.BrowserError("No file input found on the page.")
        target_id = file_fields[0]["id"]

    payload = {target_id: _encode_files(args.files)}
    result = br.call_dom_async(
        b,
        f"window.__autopen.fillBatch({json.dumps(payload)}, 1)",
        args.tab,
        timeout=25.0,
    )
    result["browser"] = b
    return _out(result)


def cmd_click(args: argparse.Namespace) -> int:
    b = br.detect_browser(args.browser)
    target = args.target
    if args.next:
        target = "next"
    elif args.prev:
        target = "prev"
    elif args.submit:
        target = "submit"
    if not target:
        raise SystemExit("Provide a button id (e.g. b0) or --next / --prev / --submit.")

    old_snap = br.call_dom_sync(b, "window.__autopen.scan(false)", args.tab)
    click_res = br.call_dom_sync(
        b,
        f"window.__autopen.clickButton({json.dumps(target)}, {json.dumps(bool(args.confirm_submit))})",
        args.tab,
    )
    out: dict[str, Any] = {"browser": b, "click": click_res}
    if click_res.get("ok"):
        out["after"] = _wait_after_click(b, args.tab, old_snap["url"], len(old_snap["fields"]), args.wait)
    return _out(out)


def cmd_capture(args: argparse.Namespace) -> int:
    b = br.detect_browser(args.browser)
    cap = br.call_dom_sync(b, "window.__autopen.capture()", args.tab)
    safe_items = [it for it in cap["items"] if not is_sensitive_field(it)]
    skipped = len(cap["items"]) - len(safe_items)

    if args.dry_run:
        return _out(
            {
                "browser": b,
                "url": cap["url"],
                "dry_run": True,
                "would_save": len(safe_items),
                "skipped_sensitive": skipped,
                "items": safe_items,
            }
        )

    store = FormStore(args.data_dir)
    try:
        counts = store.remember_batch(safe_items)
    finally:
        store.close()
    return _out(
        {
            "browser": b,
            "url": cap["url"],
            "skipped_sensitive": skipped,
            **counts,
        }
    )


def cmd_remember(args: argparse.Namespace) -> int:
    store = FormStore(args.data_dir)
    try:
        row_id = store.remember(
            label=args.label,
            answer=args.answer,
            field_name=args.field_name or "",
            section=args.section or "",
            domain=args.domain or "",
        )
    finally:
        store.close()
    return _out({"saved_id": row_id, "label": args.label, "domain": args.domain or ""})


def cmd_search(args: argparse.Namespace) -> int:
    store = FormStore(args.data_dir)
    try:
        hits = store.search(args.query, top_k=args.top)
    finally:
        store.close()
    return _out({"query": args.query, "hits": hits})


def cmd_profile(args: argparse.Namespace) -> int:
    store = FormStore(args.data_dir)
    try:
        if args.action == "show":
            return _out({"profile_path": str(store.profile_path), "profile": store.load_profile()})
        if args.action == "set":
            if not args.key or args.value is None:
                raise SystemExit("Usage: autopen profile set <key> <value>")
            prof = store.save_profile({args.key: args.value})
            return _out({"updated": args.key, "profile": prof})
        if args.action == "unset":
            if not args.key:
                raise SystemExit("Usage: autopen profile unset <key>")
            prof = store.save_profile({args.key: ""})
            return _out({"removed": args.key, "profile": prof})
        if args.action == "import":
            if not args.key:
                raise SystemExit("Usage: autopen profile import <path.yaml|json>")
            data = yaml.safe_load(Path(args.key).read_text(encoding="utf-8")) or {}
            flat = store._flatten_profile(data)
            prof = store.save_profile(flat)
            return _out({"imported_keys": sorted(flat.keys()), "profile": prof})
    finally:
        store.close()
    return 1


def cmd_tabs(args: argparse.Namespace) -> int:
    return _out(br.list_tabs(args.browser))


def cmd_open(args: argparse.Namespace) -> int:
    return _out(br.open_url(args.browser, args.url, wait_load=args.wait, background=args.background))


def cmd_close(args: argparse.Namespace) -> int:
    ok = br.close_tab(args.browser, args.tab)
    return _out({"closed": ok, "tab": args.tab})


def cmd_stats(args: argparse.Namespace) -> int:
    store = FormStore(args.data_dir)
    try:
        return _out(store.stats())
    finally:
        store.close()


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="autopen", description=__doc__)
    p.add_argument("--data-dir", type=Path, default=None, help="Override store directory (default: ~/.local/share/autopen)")
    sub = p.add_subparsers(dest="cmd", required=True)

    p_scan = sub.add_parser("scan", help="Scan visible form fields and buttons on the active tab")
    _add_browser_args(p_scan)
    p_scan.add_argument("--include-hidden", action="store_true", help="Include hidden fields")
    p_scan.set_defaults(func=cmd_scan)

    p_plan = sub.add_parser("plan", help="Scan fields and retrieve ranked suggestions from profile + answer store")
    _add_browser_args(p_plan)
    p_plan.add_argument("--top", type=int, default=3, help="Max candidates per field (default: 3)")
    p_plan.set_defaults(func=cmd_plan)

    p_fill = sub.add_parser("fill", help="Batch-fill form fields with validation and automatic retry")
    _add_browser_args(p_fill)
    p_fill.add_argument("--json", help='JSON object mapping field IDs to values, e.g. \'{"f0":"Male","f2":"David"}\'')
    p_fill.add_argument("--file", help="Path to JSON file mapping field IDs to values")
    p_fill.add_argument("--auto", action="store_true", help="Auto-fill high-confidence suggestions from store")
    p_fill.add_argument("--min-conf", type=float, default=0.78, help="Min confidence for --auto (default: 0.78)")
    p_fill.add_argument("--overwrite", action="store_true", help="Allow --auto to overwrite already-filled fields")
    p_fill.add_argument("--retries", type=int, default=2, help="Automatic retry passes on error/mismatch (default: 2)")
    p_fill.add_argument("--next", action="store_true", help="Click Next/Continue if all fields succeed")
    p_fill.add_argument("--submit", action="store_true", help="Click Submit if all fields succeed (requires --confirm-submit)")
    p_fill.add_argument("--confirm-submit", action="store_true", help="Explicitly confirm pressing a submit button")
    p_fill.set_defaults(func=cmd_fill)

    p_attach = sub.add_parser("attach", help="Attach one or more local files to a file input (field id or 'auto')")
    _add_browser_args(p_attach)
    p_attach.add_argument("field_id", help="Target file input id (e.g. f0) or 'auto' for the first file input")
    p_attach.add_argument("files", nargs="+", help="Local file path(s) to attach")
    p_attach.set_defaults(func=cmd_attach)

    p_click = sub.add_parser("click", help="Click a form button (by id or --next/--prev/--submit)")
    _add_browser_args(p_click)
    p_click.add_argument("target", nargs="?", help="Button id (b0, b1, ...) or next/prev/submit")
    p_click.add_argument("--next", action="store_true", help="Click the primary Next/Continue button")
    p_click.add_argument("--prev", action="store_true", help="Click the Previous/Back button")
    p_click.add_argument("--submit", action="store_true", help="Click Submit (requires --confirm-submit)")
    p_click.add_argument("--confirm-submit", action="store_true", help="Explicitly confirm pressing a submit button")
    p_click.add_argument("--wait", type=float, default=3.0, help="Seconds to wait for step/page change (default: 3.0)")
    p_click.set_defaults(func=cmd_click)

    p_cap = sub.add_parser("capture", help="Save currently filled non-sensitive fields into the answer store")
    _add_browser_args(p_cap)
    p_cap.add_argument("--dry-run", action="store_true", help="Show what would be saved without writing")
    p_cap.set_defaults(func=cmd_capture)

    p_rem = sub.add_parser("remember", help="Manually store a (label, answer) pair with semantic embedding")
    p_rem.add_argument("--label", required=True, help="Question or field label")
    p_rem.add_argument("--answer", required=True, help="Answer text")
    p_rem.add_argument("--field-name", default="", help="Optional HTML field name")
    p_rem.add_argument("--section", default="", help="Optional form section heading")
    p_rem.add_argument("--domain", default="", help="Optional domain")
    p_rem.set_defaults(func=cmd_remember)

    p_search = sub.add_parser("search", help="Hybrid lexical + multilingual semantic search over saved answers")
    p_search.add_argument("query", help="Field label or question to look up")
    p_search.add_argument("--top", type=int, default=5, help="Max results (default: 5)")
    p_search.set_defaults(func=cmd_search)

    p_prof = sub.add_parser("profile", help="Inspect or edit canonical profile YAML")
    p_prof.add_argument("action", choices=["show", "set", "unset", "import"], default="show", nargs="?")
    p_prof.add_argument("key", nargs="?")
    p_prof.add_argument("value", nargs="?")
    p_prof.set_defaults(func=cmd_profile)

    p_tabs = sub.add_parser("tabs", help="List open tabs in Safari or Brave")
    p_tabs.add_argument("--browser", "-b", default="auto", choices=["auto", "safari", "brave"])
    p_tabs.set_defaults(func=cmd_tabs)

    p_open = sub.add_parser("open", help="Open a URL in a new tab and wait for load")
    p_open.add_argument("url", help="URL to open")
    p_open.add_argument("--browser", "-b", default="auto", choices=["auto", "safari", "brave"])
    p_open.add_argument("--background", action="store_true", help="Do not switch active tab (Safari)")
    p_open.add_argument("--wait", type=float, default=8.0, help="Load timeout in seconds")
    p_open.set_defaults(func=cmd_open)

    p_close = sub.add_parser("close", help="Close a specific tab")
    p_close.add_argument("--browser", "-b", default="auto", choices=["auto", "safari", "brave"])
    p_close.add_argument("--tab", "-t", required=True, help="Tab spec to close")
    p_close.set_defaults(func=cmd_close)

    p_stats = sub.add_parser("stats", help="Show store path, profile keys, and answer count")
    p_stats.set_defaults(func=cmd_stats)

    return p


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    try:
        return args.func(args)
    except br.BrowserError as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
