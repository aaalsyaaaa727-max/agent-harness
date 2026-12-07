"""Environment Perception — Headless Browser Visual & Runtime Verifier (v8).

Gives Muse real "eyes" on Web / 3D deliverables without requiring any
external API key or mandatory pip package:
  - Accepts a live URL (`http://...`), a local `.html` file, or a built
    directory (e.g. `dist/`). For local files/dirs, starts an ephemeral
    `127.0.0.1` HTTP server on an OS-assigned port so ES modules, WASM
    (e.g. Draco), and IndexedDB work identically to production.
  - Auto-detects available runtime engine in priority order:
      1. Python Playwright (`playwright.sync_api`) — full console errors,
         uncaught pageerrors, 390px horizontal overflow check, and PNG
         screenshots at Desktop (1280x800) + Mobile (390x844).
      2. System Chromium/Chrome CLI (`chromium` / `google-chrome` /
         `chromium-browser`) — headless screenshots + DOM dump fallback.
      3. Graceful `unavailable` status if neither is installed.
"""
from __future__ import annotations

import functools
import http.server
import json
import shutil
import socketserver
import subprocess
import threading
from pathlib import Path
from typing import Any

from . import logs_mgmt


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return


class _LocalStaticServer:
    """Ephemeral 127.0.0.1 static HTTP server for local HTML / dist/ verification."""

    def __init__(self, directory: Path):
        self.directory = directory
        self._httpd: socketserver.TCPServer | None = None
        self._thread: threading.Thread | None = None
        self.port: int = 0

    def __enter__(self) -> "_LocalStaticServer":
        handler = functools.partial(_QuietHandler, directory=str(self.directory))
        socketserver.TCPServer.allow_reuse_address = True
        self._httpd = socketserver.TCPServer(("127.0.0.1", 0), handler)
        self.port = int(self._httpd.server_address[1])
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()


def _parse_viewports(raw: str) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    for item in (raw or "1280x800,390x844").split(","):
        item = item.strip().lower()
        if "x" not in item:
            continue
        w_s, h_s = item.split("x", 1)
        try:
            w, h = int(w_s), int(h_s)
            if 200 <= w <= 3840 and 200 <= h <= 2160:
                out.append((w, h))
        except ValueError:
            continue
    return out or [(1280, 800), (390, 844)]


def _detect_chromium_bin() -> str | None:
    for name in ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable"):
        found = shutil.which(name)
        if found:
            return found
    # Fallback: check local Playwright browser cache (~/.cache/ms-playwright)
    pw_cache = Path.home() / ".cache" / "ms-playwright"
    if pw_cache.is_dir():
        for pattern in ("chromium-*/chrome-linux/chrome", "chromium-*/chrome-linux64/chrome", "chromium_headless_shell-*/chrome-linux/headless_shell", "chromium_headless_shell-*/chrome-headless-shell-linux64/chrome-headless-shell"):  # last pattern: local merge fix, this host layout
            matches = sorted(pw_cache.glob(pattern), reverse=True)
            for m in matches:
                if m.is_file():
                    return str(m)
    return None


def _run_with_playwright(
    url: str,
    out_dir: Path,
    viewports: list[tuple[int, int]],
    wait_ms: int,
) -> dict:
    from playwright.sync_api import sync_playwright  # type: ignore[import-not-found]

    console_errors: list[str] = []
    page_errors: list[str] = []
    failed_requests: list[str] = []
    viewport_results: list[dict] = []
    screenshots: list[str] = []

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            for w, h in viewports:
                context = browser.new_context(viewport={"width": w, "height": h})
                page = context.new_page()
                vp_console: list[str] = []
                vp_pageerr: list[str] = []

                def _on_console(msg, _c=vp_console):
                    if msg.type == "error":
                        txt = msg.text[:300]
                        _c.append(txt)
                        if txt not in console_errors:
                            console_errors.append(txt)

                def _on_pageerror(err, _e=vp_pageerr):
                    txt = str(err)[:300]
                    _e.append(txt)
                    if txt not in page_errors:
                        page_errors.append(txt)

                def _on_reqfail(req):
                    txt = f"{req.method} {req.url} ({req.failure})"[:300]
                    if txt not in failed_requests:
                        failed_requests.append(txt)

                page.on("console", _on_console)
                page.on("pageerror", _on_pageerror)
                page.on("requestfailed", _on_reqfail)

                page.goto(url, wait_until="networkidle", timeout=30000)
                if wait_ms > 0:
                    page.wait_for_timeout(wait_ms)

                metrics = page.evaluate(
                    """() => ({
                        scrollWidth: document.documentElement.scrollWidth,
                        innerWidth: window.innerWidth,
                        title: document.title || "",
                        bodyTextLen: (document.body && document.body.innerText || "").trim().length
                    })"""
                )
                overflow = int(metrics["scrollWidth"]) > int(metrics["innerWidth"]) + 1
                shot_path = out_dir / f"viewport_{w}x{h}.png"
                page.screenshot(path=str(shot_path), full_page=False)
                screenshots.append(str(shot_path))
                viewport_results.append({
                    "viewport": f"{w}x{h}",
                    "overflow_x": overflow,
                    "scroll_width": metrics["scrollWidth"],
                    "inner_width": metrics["innerWidth"],
                    "title": metrics["title"],
                    "body_text_len": metrics["bodyTextLen"],
                    "console_errors": len(vp_console),
                    "page_errors": len(vp_pageerr),
                    "screenshot": str(shot_path),
                })
                context.close()
        finally:
            browser.close()

    overflow_any = any(v["overflow_x"] for v in viewport_results)
    passed = (not console_errors) and (not page_errors) and (not overflow_any)
    return {
        "engine": "playwright",
        "pass": passed,
        "console_errors": console_errors[:20],
        "page_errors": page_errors[:20],
        "failed_requests": failed_requests[:20],
        "overflow_detected": overflow_any,
        "measured_runtime_signals": True,
        "viewports": viewport_results,
        "screenshots": screenshots,
    }


def _run_with_chromium_cli(
    chromium_bin: str,
    url: str,
    out_dir: Path,
    viewports: list[tuple[int, int]],
    wait_ms: int,
) -> dict:
    screenshots: list[str] = []
    viewport_results: list[dict] = []
    errors: list[str] = []

    for w, h in viewports:
        shot_path = out_dir / f"viewport_{w}x{h}.png"
        cmd = [
            chromium_bin,
            "--headless=new",
            "--disable-gpu",
            "--no-sandbox",
            f"--window-size={w},{h}",
            f"--virtual-time-budget={max(1000, wait_ms)}",
            f"--screenshot={shot_path}",
            url,
        ]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
            ok = proc.returncode == 0 and shot_path.is_file()
            if not ok:
                errors.append((proc.stderr or f"exit {proc.returncode}")[:200])
            else:
                screenshots.append(str(shot_path))
            viewport_results.append({
                "viewport": f"{w}x{h}",
                "screenshot": str(shot_path) if ok else None,
                "captured": ok,
            })
        except (OSError, subprocess.TimeoutExpired) as exc:
            errors.append(str(exc)[:200])

    return {
        "engine": "chromium-cli",
        "pass": len(screenshots) == len(viewports) and not errors,
        "console_errors": errors,
        "page_errors": [],
        "failed_requests": [],
        "overflow_detected": None,
        "measured_runtime_signals": False,
        "viewports": viewport_results,
        "screenshots": screenshots,
        "note": "Chromium CLI 截屏模式（仅实拍截图；Console 错误与 390px 溢出未测量，如需捕获可按需安装 playwright）。",
    }


def perceive_web(
    target: str,
    *,
    out_dir: str | None = None,
    viewports: str = "1280x800,390x844",
    wait_ms: int = 1200,
    run_id: str | None = None,
) -> dict:
    """Capture desktop + mobile screenshots and runtime error signals."""
    vp_list = _parse_viewports(viewports)
    save_dir = (
        Path(out_dir).expanduser().resolve()
        if out_dir
        else logs_mgmt.get_logs_dir() / "screenshots" / (run_id or "adhoc")
    )
    save_dir.mkdir(parents=True, exist_ok=True)

    is_url = target.startswith(("http://", "https://"))
    server_dir: Path | None = None
    url_suffix = ""
    if not is_url:
        p = Path(target).expanduser().resolve()
        if not p.exists():
            raise FileNotFoundError(f"target not found: {p}")
        if p.is_file():
            server_dir = p.parent
            url_suffix = f"/{p.name}"
        else:
            server_dir = p
            url_suffix = "/index.html" if (p / "index.html").is_file() else "/"

    def _execute(live_url: str) -> dict:
        try:
            import playwright.sync_api  # noqa: F401
            return _run_with_playwright(live_url, save_dir, vp_list, wait_ms)
        except ImportError:
            pass
        chromium = _detect_chromium_bin()
        if chromium:
            return _run_with_chromium_cli(chromium, live_url, save_dir, vp_list, wait_ms)
        return {
            "engine": "unavailable",
            "pass": False,
            "console_errors": [],
            "page_errors": [],
            "failed_requests": [],
            "overflow_detected": None,
            "measured_runtime_signals": False,
            "viewports": [],
            "screenshots": [],
            "note": "本机未检测到 playwright 或 chromium 可执行文件，无法执行无头视觉渲染。",
        }

    if is_url:
        result = _execute(target)
        result["target"] = target
    else:
        assert server_dir is not None
        with _LocalStaticServer(server_dir) as srv:
            live_url = f"http://127.0.0.1:{srv.port}{url_suffix}"
            result = _execute(live_url)
            result["target"] = str(target)
            result["served_url"] = live_url

    # Persist report JSON so `autopilot audit --from-see` can consume it
    report_path = save_dir / "perception_report.json"
    report_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    result["report_path"] = str(report_path)
    return result
