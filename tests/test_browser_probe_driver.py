from __future__ import annotations

import subprocess

from conftest import _failure_detail, _playwright_node


def test_browser_probe_driver_caches_missing_playwright(monkeypatch) -> None:
    calls = 0

    monkeypatch.setattr("conftest.shutil.which", lambda name: "/usr/bin/node")

    def missing(*args, **kwargs):
        nonlocal calls
        calls += 1
        return subprocess.CompletedProcess(args[0], 1, "", "module not found")

    monkeypatch.setattr("conftest.subprocess.run", missing)
    _playwright_node.cache_clear()
    try:
        assert _playwright_node() == (
            None,
            "Playwright is not installed for /usr/bin/node: module not found",
        )
        assert _playwright_node() == (
            None,
            "Playwright is not installed for /usr/bin/node: module not found",
        )
        assert calls == 1
    finally:
        _playwright_node.cache_clear()


def test_browser_probe_failure_detail_keeps_root_cause_and_tail() -> None:
    lines = ["browserType.launch: sandbox denied", *(f"frame {i}" for i in range(30)), "exit 1"]

    detail = _failure_detail("\n".join(lines))

    assert "browserType.launch: sandbox denied" in detail
    assert "frame 29" in detail
    assert "exit 1" in detail


def test_malformed_fixture_path_returns_404_and_probe_survives(tmp_path):
    import pytest

    from conftest import run_browser_probe
    from xy.export import find_chromium

    chromium = find_chromium()
    if not chromium:
        pytest.skip("Chromium unavailable")
    document = """<body><script>
(async()=>{ const r=await fetch('/%E0%A4%A');
document.body.setAttribute('data-path',JSON.stringify({status:r.status})); })();
</script></body>"""
    assert run_browser_probe(
        chromium, document, tmp_path / "path.html", "data-path", label="malformed path"
    ) == {"status": 404}


def test_probe_process_deadline_preserves_dom_diagnostics(monkeypatch, tmp_path):
    from conftest import _dump_dom
    from xy.export import find_chromium

    captured = {}
    monkeypatch.setattr("conftest._playwright_node", lambda: ("node", None))

    def run(*args, **kwargs):
        captured.update(kwargs)
        return subprocess.CompletedProcess(args[0], 0, "<body>missing result</body>", "")

    monkeypatch.setattr("conftest.subprocess.run", run)
    dom, failure = _dump_dom(find_chromium(), tmp_path / "page.html", "data-result")
    assert failure is None and "missing result" in dom
    # Launch (15), navigation (15), result wait (20), plus DOM capture/cleanup.
    assert captured["timeout"] >= 15 + 15 + 20 + 15


def test_navigation_timeout_still_returns_available_dom(tmp_path):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Event, Thread

    import pytest

    from conftest import run_browser_probe
    from xy.export import find_chromium

    chromium = find_chromium()
    if not chromium:
        pytest.skip("Chromium unavailable")
    release = Event()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            release.wait(25)
            self.send_response(200)
            self.end_headers()

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    document = f"""<body data-navigation='{{"ready":true}}'>
<img src="http://127.0.0.1:{server.server_port}/never-load"></body>"""
    try:
        result = run_browser_probe(
            chromium,
            document,
            tmp_path / "navigation.html",
            "data-navigation",
            label="navigation diagnostics",
        )
    finally:
        release.set()
        server.shutdown()
        server.server_close()
        thread.join()
    assert result == {"ready": True}
