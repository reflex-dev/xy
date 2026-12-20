"""End-to-end probe for the Reflex integration (reflex-integration.md §1/§2).

Drives headless Chromium at a *running* XY Reflex showcase app (see
examples/reflex: `reflex run`) and asserts the load-bearing claims of the
design:

1. ONE physical websocket to the backend carries both the app plane and the
   chart data plane (socket.io namespace multiplexing) — counted via CDP.
2. The charts paint real pixels from binary socket payloads (screenshot
   evidence; there are no HTTP data endpoints to fall back on) — including
   the §6 fastapi-parity drilldown chart's density surface.
3. Deep zoom drills the 1M-point density scatter to exact points
   (density_view round-trips over the socket, §16), and hovering a drilled
   point closes the semantic loop: kernel pick -> reflex event -> state
   delta -> DOM readout.
4. Streaming: clicking "go live" grows the live trace via `append` pushes.
5. Composition: toggling the §9 cond swaps the composed board for
   `rx.foreach` small multiples over a `list[DataHandle]` var — new plan
   charts mount and subscribe live.
6. Dashboard bars (interaction spec §11): real pointer clicks on a
   horizontal ranking bar and on a normalized stacked segment reach
   `on_point_click`, whose envelope carries the bar's `key`, `series` and
   `event_fields` into Reflex state; hovering reaches `on_point_hover`.
7. Kind coverage: the /kinds page mounts and paints **every chart kind**
   (20 data-bound plan charts + 7 static composites), pixel-probed per
   `kind-<name>` cell — the compile guarantee is backed by a render
   guarantee.

Usage:
    python3 scripts/reflex_ws_smoke.py [--frontend http://localhost:3100]

Stdlib only (repo CDP driver + a minimal PNG reader); needs the demo app
already serving and a Chromium binary.
"""

from __future__ import annotations

import argparse
import base64
import json
import shutil
import struct
import sys
import time
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "python"))

from xy._chromium import ChromiumSession  # noqa: E402

CHROMIUM_CANDIDATES = [
    "/opt/pw-browsers/chromium",
    "chromium",
    "chromium-browser",
    "google-chrome",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
]


def find_chromium() -> str:
    for candidate in CHROMIUM_CANDIDATES:
        path = Path(candidate)
        if path.is_dir():
            for sub in ("chrome-linux/chrome", "chrome"):
                if (path / sub).exists():
                    return str(path / sub)
            hits = sorted(path.glob("**/chrome"))
            if hits:
                return str(hits[0])
        resolved = shutil.which(candidate) if not path.is_absolute() else candidate
        if resolved and Path(resolved).exists() and not Path(resolved).is_dir():
            return resolved
    raise SystemExit("no chromium found; set --chromium")


def decode_png(data: bytes) -> tuple[int, int, int, bytearray]:
    """Minimal PNG reader (8-bit RGB/RGBA, no interlace) -> (w, h, channels, pixels)."""
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("not a PNG")
    pos, width, height, channels, idat = 8, 0, 0, 0, b""
    while pos < len(data):
        (length,) = struct.unpack(">I", data[pos : pos + 4])
        ctype = data[pos + 4 : pos + 8]
        body = data[pos + 8 : pos + 8 + length]
        pos += 12 + length
        if ctype == b"IHDR":
            width, height, depth, color, _, _, interlace = struct.unpack(">IIBBBBB", body)
            if depth != 8 or interlace:
                raise ValueError("unsupported PNG variant")
            channels = {2: 3, 6: 4}[color]
        elif ctype == b"IDAT":
            idat += body
        elif ctype == b"IEND":
            break
    raw = zlib.decompress(idat)
    stride = width * channels
    out = bytearray(width * height * channels)
    prev = bytearray(stride)
    src = 0
    for y in range(height):
        filt = raw[src]
        src += 1
        line = bytearray(raw[src : src + stride])
        src += stride
        if filt == 1:  # Sub
            for i in range(channels, stride):
                line[i] = (line[i] + line[i - channels]) & 0xFF
        elif filt == 2:  # Up
            for i in range(stride):
                line[i] = (line[i] + prev[i]) & 0xFF
        elif filt == 3:  # Average
            for i in range(stride):
                a = line[i - channels] if i >= channels else 0
                line[i] = (line[i] + ((a + prev[i]) >> 1)) & 0xFF
        elif filt == 4:  # Paeth
            for i in range(stride):
                a = line[i - channels] if i >= channels else 0
                b = prev[i]
                c = prev[i - channels] if i >= channels else 0
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                pr = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                line[i] = (line[i] + pr) & 0xFF
        out[y * stride : (y + 1) * stride] = line
        prev = line
    return width, height, channels, out


def ink_fraction(png: bytes, rect: dict, dpr: float) -> float:
    """Fraction of pixels inside rect that differ from near-white."""
    width, height, channels, px = decode_png(png)
    x0 = max(0, int(rect["x"] * dpr))
    y0 = max(0, int(rect["y"] * dpr))
    x1 = min(width, int((rect["x"] + rect["w"]) * dpr))
    y1 = min(height, int((rect["y"] + rect["h"]) * dpr))
    total = max(1, (x1 - x0) * (y1 - y0))
    ink = 0
    for y in range(y0, y1):
        row = (y * width) * channels
        for x in range(x0, x1):
            o = row + x * channels
            if px[o] < 245 or px[o + 1] < 245 or px[o + 2] < 245:
                ink += 1
    return ink / total


class Probe:
    """One attached tab with Runtime/Network/Input access."""

    def __init__(self, session: ChromiumSession, url: str) -> None:
        self.s = session
        target = session._call("Target.createTarget", {"url": "about:blank"})
        attached = session._call(
            "Target.attachToTarget", {"targetId": target["targetId"], "flatten": True}
        )
        self.sid = attached["sessionId"]
        self._call("Network.enable")
        self._call("Page.enable")
        self._call("Runtime.enable")
        # NOTE: no Emulation.setDeviceMetricsOverride here — with emulation
        # active, synthetic mouseMoved events stop producing the pointermove
        # stream hover picking listens to (wheel/click still work). Headless
        # runs at its default viewport instead; rect-relative math below
        # keeps the assertions layout-independent.
        self._call("Page.navigate", {"url": url})

    def _call(self, method: str, params: dict | None = None, timeout_s: float = 60.0):
        return self.s._call(method, params, session_id=self.sid, timeout_s=timeout_s)

    def eval(self, expression: str, timeout_s: float = 30.0):
        reply = self._call(
            "Runtime.evaluate",
            {"expression": expression, "returnByValue": True, "awaitPromise": True},
            timeout_s=timeout_s,
        )
        if reply.get("exceptionDetails"):
            raise RuntimeError(f"page exception: {json.dumps(reply['exceptionDetails'])[:400]}")
        return reply.get("result", {}).get("value")

    def wait_for(self, expression: str, *, timeout_s: float = 60.0, label: str = "condition"):
        deadline = time.monotonic() + timeout_s
        last = None
        while time.monotonic() < deadline:
            last = self.eval(expression)
            if last:
                return last
            time.sleep(0.25)
        raise SystemExit(f"timeout waiting for {label}; last={last!r}")

    def backend_websockets(self) -> list[str]:
        """Websockets to the app backend (excludes vite's dev-mode HMR socket)."""
        self.eval("1")  # pump queued CDP events
        urls: list[str] = []
        for (sid, method), events in self.s._events.items():
            if sid == self.sid and method == "Network.webSocketCreated":
                urls.extend(e.get("url", "") for e in events)
        return [u for u in urls if "/_event" in u or "/_xy" in u]

    def sent_ws_frames(self, needle: str) -> list[str]:
        """Payloads of sent websocket frames containing `needle`."""
        self.eval("1")
        out: list[str] = []
        for (sid, method), events in self.s._events.items():
            if sid == self.sid and method == "Network.webSocketFrameSent":
                for e in events:
                    data = e.get("response", {}).get("payloadData", "")
                    if needle in data:
                        out.append(data)
        return out

    def screenshot(self) -> bytes:
        shot = self._call(
            "Page.captureScreenshot",
            {"format": "png", "captureBeyondViewport": True},
            timeout_s=60.0,
        )
        return base64.b64decode(shot["data"])

    def rect(self, element_id: str, *, page_coords: bool = False) -> dict:
        scroll = "window.scrollX, window.scrollY" if page_coords else "0, 0"
        return self.eval(
            f"(() => {{ const [sx, sy] = [{scroll}];"
            f" const r = document.getElementById('{element_id}').getBoundingClientRect();"
            " return {x: r.x + sx, y: r.y + sy, w: r.width, h: r.height}; })()"
        )

    def scroll_to(self, element_id: str) -> None:
        self.eval(
            f"document.getElementById('{element_id}')"
            ".scrollIntoView({block: 'center', behavior: 'instant'})"
        )
        time.sleep(0.3)

    def mouse(self, kind: str, x: float, y: float, **extra):
        self._call(
            "Input.dispatchMouseEvent",
            {"type": kind, "x": x, "y": y, **extra},
        )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--frontend", default="http://localhost:3100")
    parser.add_argument("--chromium", default=None)
    parser.add_argument("--screenshot", default=None, help="save the final page PNG here")
    args = parser.parse_args()

    chromium = args.chromium or find_chromium()
    print(f"chromium: {chromium}")
    failures: list[str] = []

    with ChromiumSession(chromium, gl="software", sandbox=False) as session:
        probe = Probe(session, args.frontend)

        # 1) every chart mounts a view (ten live sources + two static charts;
        #    composite plan views mount as their data handles hydrate; the §9
        #    foreach multiples mount only after the cond toggle, step 6)
        probe.wait_for(
            "window.__xy_views && window.__xy_views.size >= 10",
            timeout_s=120.0,
            label="mounted chart views",
        )
        print("mounted views:", probe.eval("Array.from(window.__xy_views.keys()).sort()"))

        # 2) exactly one physical websocket to the backend for both planes
        time.sleep(1.5)
        ws = probe.backend_websockets()
        print(f"backend websockets: {len(ws)}")
        if len(ws) != 1:
            failures.append(f"expected exactly 1 backend websocket (shared transport), got {ws}")

        # 2b) the static mounts (the §5 payload-asset chart and the §7 direct
        #     Chart) never subscribe. The ten live sources — two figure vars
        #     (§2 histogram, §3 live), three inline() tokens (orbits, §6
        #     drilldown, legend-cats), and five data-bound plan charts (§1
        #     cloud, §4 overview + detail, §8 bound, §9 board), whose composed
        #     xyp1 tokens sub once their data handles hydrate — each sub.
        subs = probe.sent_ws_frames('"sub"')
        print(f"sub frames sent: {len(subs)}")
        if len(subs) < 10:
            failures.append(f"expected >= 10 sub frames (live sources), got {len(subs)}")

        # 3) pixels: every chart paints ink inside its rect (full-page shot,
        #    rects in page coordinates so below-the-fold charts count too).
        #    The §6 drilldown's first payload bins its full source (100M at
        #    the default XY_LIVE_POINTS), so wait for its trace explicitly.
        probe.wait_for(
            "(() => { const v = window.__xy_views.get('drilldown');"
            " return !!(v && v.gpuTraces && v.gpuTraces[0]); })()",
            timeout_s=120.0,
            label="drilldown density payload",
        )
        time.sleep(1.0)
        png = probe.screenshot()
        checks = (
            ("cloud", 0.02),
            ("hist", 0.02),
            ("live", 0.005),
            ("inline", 0.005),
            ("drilldown", 0.02),
            ("bound", 0.02),
        )
        for chart_id, min_ink in checks:
            frac = ink_fraction(png, probe.rect(chart_id, page_coords=True), 1.0)
            print(f"{chart_id}: ink fraction {frac:.2%}")
            if frac < min_ink:
                failures.append(f"{chart_id} looks blank ({frac:.2%} < {min_ink:.0%})")

        # 4) deep zoom drills density -> exact points (§16 over the socket) …
        probe.scroll_to("cloud")
        rect = probe.rect("cloud")
        cx, cy = rect["x"] + rect["w"] * 0.55, rect["y"] + rect["h"] * 0.5
        probe.mouse("mouseMoved", cx, cy)
        for _ in range(16):
            probe.mouse("mouseWheel", cx, cy, deltaX=0, deltaY=-240)
            time.sleep(0.15)
        probe.wait_for(
            "(() => { const g = window.__xy_views.get('cloud').gpuTraces[0];"
            " return !!(g && (g.drill || g.tier !== 'density')); })()",
            timeout_s=60.0,
            label="density drill to exact points",
        )
        print("drill: density tier swapped to exact points")

        # … and hovering a drilled point closes the semantic event loop:
        # GPU pick -> socket pick round-trip -> reflex event -> state delta.
        try:
            point = probe.wait_for(
                """(() => {
                  const v = window.__xy_views.get('cloud');
                  if (!v || v._interactionTransitionActive()) return null;
                  const r = v.canvas.getBoundingClientRect();
                  for (let y = 0; y < r.height; y += 2) {
                    for (let x = 0; x < r.width; x += 2) {
                      if (v._pickAt(x, y)) return {x: r.left + x, y: r.top + y};
                    }
                  }
                  return null;
                })()""",
                timeout_s=15.0,
                label="pickable drilled point",
            )
            probe.mouse("mouseMoved", point["x"], point["y"])
            found_row = probe.wait_for(
                "(document.body.innerText.match(/x=-?[0-9.]+/) || [null])[0]",
                timeout_s=15.0,
                label="hover readout",
            )
            print(f"hover readout shows picked row: {found_row!r}")
        except SystemExit:
            failures.append("hover over drilled points never updated the reflex readout")

        # 5) streaming: click go-live, live trace vertex count must grow
        n_before = probe.eval("(window.__xy_views.get('live').gpuTraces[0] || {n: 0}).n || 0")
        probe.scroll_to("stream-btn")  # the button sits below the fold
        btn = probe.eval(
            "(() => { const b = document.getElementById('stream-btn');"
            " const r = b.getBoundingClientRect();"
            " return {x: r.x + r.width / 2, y: r.y + r.height / 2}; })()"
        )
        probe.mouse("mouseMoved", btn["x"], btn["y"])
        probe.mouse("mousePressed", btn["x"], btn["y"], button="left", buttons=1, clickCount=1)
        probe.mouse("mouseReleased", btn["x"], btn["y"], button="left", buttons=0, clickCount=1)
        probe.wait_for(
            "(() => { const g = window.__xy_views.get('live').gpuTraces[0];"
            f" return !!(g && g.n > {n_before} + 2); }})()",
            timeout_s=30.0,
            label="live trace growing via append pushes",
        )
        n_after = probe.eval("window.__xy_views.get('live').gpuTraces[0].n")
        print(f"live stream: {n_before} -> {n_after} vertices (append pushes)")

        # 6) §9 cond/foreach: toggling the split swaps the cond branch from
        #    the composed board to an rx.foreach grid of plan charts bound to
        #    a list[DataHandle] var — the board unmounts, three multiples
        #    mount and sub (net +2 views). The unmounted board must leave
        #    the view registry (issue #548: React clears DOM refs before
        #    effect cleanup), so the counts are exact, both ways.
        #    Settle the baseline first: a chart registering late would
        #    otherwise shift the exact count after `views_before` is read.
        #    One in-page poll bounds the whole wait: it resolves once the
        #    size has been unchanged for settle_quiet_ms (1.5 seconds) and
        #    gives up after settle_limit_ms (30 seconds); the CDP call gets
        #    5 seconds of slack beyond that, so a stalled page cannot hang it.
        settle_quiet_ms = 1_500  # 1.5 seconds without a registry change
        settle_limit_ms = 30_000  # 30 seconds maximum wait
        views_before = probe.eval(
            "new Promise((resolve) => {"
            " const start = performance.now();"
            " let size = window.__xy_views.size, since = start;"
            " const tick = () => {"
            "  const now = performance.now(), next = window.__xy_views.size;"
            "  if (next !== size) { size = next; since = now; }"
            f"  if (now - since >= {settle_quiet_ms}) return resolve(size);"
            f"  if (now - start >= {settle_limit_ms}) return resolve(null);"
            "  setTimeout(tick, 250);"  # poll every 250 milliseconds
            " };"
            " tick();"
            "})",
            timeout_s=settle_limit_ms / 1000 + 5.0,
        )
        if views_before is None:
            raise SystemExit("timeout waiting for the view registry to settle")
        assert probe.eval("window.__xy_views.has('board')"), "board view not mounted"

        def click_split() -> None:
            probe.scroll_to("split-btn")
            split = probe.eval(
                "(() => { const b = document.getElementById('split-btn');"
                " const r = b.getBoundingClientRect();"
                " return {x: r.x + r.width / 2, y: r.y + r.height / 2}; })()"
            )
            probe.mouse("mouseMoved", split["x"], split["y"])
            probe.mouse(
                "mousePressed", split["x"], split["y"], button="left", buttons=1, clickCount=1
            )
            probe.mouse(
                "mouseReleased", split["x"], split["y"], button="left", buttons=0, clickCount=1
            )

        click_split()
        probe.wait_for(
            f"window.__xy_views.size === {views_before} + 2"
            " && !document.getElementById('board') && !window.__xy_views.has('board')",
            timeout_s=30.0,
            label="small multiples mounted and the board view released after the cond toggle",
        )
        views_after = probe.eval("window.__xy_views.size")
        print(f"cond/foreach: {views_before} -> {views_after} mounted views after split toggle")
        click_split()
        probe.wait_for(
            f"window.__xy_views.size === {views_before}"
            " && window.__xy_views.has('board')"
            " && Array.from(window.__xy_views.values()).every((v) => !v._destroyed)",
            timeout_s=30.0,
            label="board remounted and the small multiples released after toggling back",
        )
        print(f"cond/foreach: back to {views_before} mounted views after toggling back")

        # 6b) dashboard bars: real CDP pointer events on bar centres. The
        #     click resolves kernel-side (pick over the socket) and lands in
        #     Reflex state with the bar's identity (interaction spec §11).
        def bar_point(view_id: str, value: float, category: int) -> dict:
            return probe.eval(
                f"(() => {{ const v = window.__xy_views.get('{view_id}');"
                " if (!v || !v.gpuTraces.length) return null;"
                f" const [cx, cy] = v._projectDataPoint('x', 'y', {value}, {category});"
                " const r = v.canvas.getBoundingClientRect();"
                " return {x: r.left + cx - v.plot.x, y: r.top + cy - v.plot.y}; })()"
            )

        def click_bar(view_id: str, value: float, category: int, expect: str) -> None:
            probe.scroll_to(view_id)
            probe.wait_for(
                f"(() => {{ const v = window.__xy_views.get('{view_id}');"
                " return !!(v && v.gpuTraces.length && v.gpuTraces[0]._cpu); })()",
                timeout_s=60.0,
                label=f"{view_id} bars mounted",
            )
            xy_point = bar_point(view_id, value, category)
            probe.mouse("mouseMoved", xy_point["x"], xy_point["y"])
            probe.mouse(
                "mousePressed", xy_point["x"], xy_point["y"], button="left", buttons=1, clickCount=1
            )
            probe.mouse(
                "mouseReleased",
                xy_point["x"],
                xy_point["y"],
                button="left",
                buttons=0,
                clickCount=1,
            )
            try:
                got = probe.wait_for(
                    "(() => { const t = document.getElementById('bar-click').textContent;"
                    f" return t.includes({json.dumps(expect)}) ? t : null; }})()",
                    timeout_s=15.0,
                    label=f"{view_id} click readout",
                )
                print(f"bars: {view_id} click -> {got!r}")
            except SystemExit:
                last = probe.eval("document.getElementById('bar-click').textContent")
                failures.append(f"{view_id}: bar click never reached on_point_click ({last!r})")

        # Ranking: Comet (row 2, 33 closed) — key and event field.
        click_bar("bars-ranking", 16.0, 2, "team-comet · lead=Casey")
        try:
            hovered = probe.wait_for(
                "(() => { const t = document.getElementById('bar-hover').textContent;"
                " return t.includes('team-comet') ? t : null; })()",
                timeout_s=15.0,
                label="bar hover readout",
            )
            print(f"bars: hover -> {hovered!r}")
        except SystemExit:
            failures.append("bar hover never reached on_point_hover")
        # Composition: Drift's "In progress" segment (14 of 27, from 9/27).
        click_bar("bars-composition", (9 + 7) / 27, 3, "team-drift · In progress")

        # 7) /kinds: every chart kind renders in the browser — 20 data-bound
        #    plan charts plus the 7 static composites. Each `kind-<name>`
        #    cell must hold a canvas that paints real ink (a compile-only
        #    guarantee is not a render guarantee).
        probe._call("Page.navigate", {"url": args.frontend.rstrip("/") + "/kinds"})
        probe.wait_for(
            "window.__xy_views && window.__xy_views.size >= 27",
            timeout_s=120.0,
            label="mounted /kinds chart views",
        )
        time.sleep(2.0)  # let late payloads paint before the pixel probe
        kinds_png = probe.screenshot()
        kind_names = [
            "scatter",
            "line",
            "area",
            "step",
            "stem",
            "bar",
            "column",
            "histogram",
            "errorbar",
            "error_band",
            "segments",
            "funnel",
            "box",
            "violin",
            "ecdf",
            "hexbin",
            "heatmap",
            "contour",
            "stairs",
            "triangle_mesh",
            "pie",
            "radar",
            "sankey",
            "polar",
            "polar_bar",
            "wind_rose",
            "facet",
        ]
        blank: list[str] = []
        for name in kind_names:
            rect_js = (
                f"(() => {{ const cell = document.getElementById('kind-{name}');"
                " if (!cell) return null;"
                " const c = cell.querySelector('canvas');"
                " if (!c) return null;"
                " const b = c.getBoundingClientRect();"
                " return {x: b.x + window.scrollX, y: b.y + window.scrollY,"
                "         w: b.width, h: b.height}; })()"
            )
            canvas_rect = probe.eval(rect_js)
            if not canvas_rect or not canvas_rect["w"] or not canvas_rect["h"]:
                failures.append(f"/kinds {name}: no mounted canvas")
                continue
            frac = ink_fraction(kinds_png, canvas_rect, 1.0)
            if frac < 0.003:
                blank.append(f"{name} ({frac:.2%})")
        if blank:
            failures.append("/kinds charts look blank: " + ", ".join(blank))
        else:
            print(f"/kinds: all {len(kind_names)} kind cells painted")

        if args.screenshot:
            Path(args.screenshot).write_bytes(probe.screenshot())
            print(f"saved {args.screenshot}")

    if failures:
        print("\nFAILURES:")
        for failure in failures:
            print(f"  - {failure}")
        raise SystemExit(1)
    print("\nxy[reflex] websocket smoke: all checks passed")


if __name__ == "__main__":
    main()
