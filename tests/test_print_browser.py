"""Printing a page with xy charts produces sharp, non-blank charts (headless Chromium).

Dashboards make their PDFs by printing the browser page. Before print support
every chart printed blank: the print media flips ``prefers-color-scheme``,
whose theme refresh re-laid out and so cleared every canvas while its repaint
waited for an animation frame that never runs before the print snapshot; and
Chrome prints a canvas repainted since its last presented frame from its
vector recording, where a whole-canvas clear erases everything beneath the
canvas element (spec/api/export.md, "Printing a page").

These tests print real pages through CDP ``Page.printToPDF`` — which
dispatches ``beforeprint``/``afterprint`` like a user's print — and read the
PDF back: the plot layer must be embedded at a power-of-two print resolution,
carry the series' pixels, and no clear-mask may hide it. The shared-host,
native-WebGL and Reflex-adapter (ESM ``index.js`` + ``renderStandalone``)
mount paths are each printed.
"""

from __future__ import annotations

import base64
import contextlib
import json
import os
import re
import time
import zlib
from collections.abc import Iterator
from pathlib import Path

import numpy as np
import pytest

import xy
from xy._chromium import ChromiumError, ChromiumSession
from xy.export import find_chromium

GREEN = (0x12, 0xB7, 0x6A)
STATIC = Path(xy.__file__).resolve().parent / "static"


def _chart():
    days = np.array(["2025-01-06", "2025-01-08", "2025-03-01", "2025-06-02"], dtype="datetime64[D]")
    return xy.scatter_chart(
        xy.links([days[0]], ["Meetings"], [days[2]], ["Wins"], color="#667085", width=2),
        xy.scatter(
            days,
            ["Wins", "Wins", "Wins", "Meetings"],
            size=[3, 1, 2, 2],
            size_range=(12, 24),
            color="#12b76a",
            dodge="y",
        ),
        title="Print probe",
        width=640,
        height=320,
    )


def _pdf_images(pdf: bytes) -> dict[int, tuple[int, int, bytes, bytes]]:
    """Flate-encoded image XObjects: {object id: (width, height, dict, pixels)}."""
    images = {}
    # The dictionary may not run past its own object: without the `endobj`
    # guard a dictionary-only object could match into the NEXT object's
    # stream and key that image to the wrong id (object order is free in PDF).
    header = rb"(\d+) 0 obj\s*<<((?:(?!endobj).)*?)>>\s*stream\r?\n"
    for match in re.finditer(header, pdf, re.S):
        head = match.group(2)
        if b"/Subtype /Image" not in head or b"/FlateDecode" not in head:
            continue
        length = int(re.search(rb"/Length (\d+)", head).group(1))
        width = int(re.search(rb"/Width (\d+)", head).group(1))
        height = int(re.search(rb"/Height (\d+)", head).group(1))
        raw = zlib.decompress(pdf[match.end() : match.end() + length])
        images[int(match.group(1))] = (width, height, head, raw)
    return images


def _plot_image(pdf: bytes, css_width: int) -> tuple[int, np.ndarray, np.ndarray]:
    """The printed plot layer: (scale, RGB pixels, alpha) — the image whose
    width is a whole multiple of the plot's CSS width."""
    images = _pdf_images(pdf)
    for _oid, (width, height, head, raw) in images.items():
        if b"/DeviceGray" in head or width % css_width:
            continue
        rgb = np.frombuffer(raw, np.uint8).reshape(height, width, 3)
        smask = re.search(rb"/SMask (\d+) 0 R", head)
        alpha = np.full((height, width), 255, np.uint8)
        if smask:
            mw, mh, _h, mraw = images[int(smask.group(1))]
            alpha = np.frombuffer(mraw, np.uint8).reshape(mh, mw)
        return width // css_width, rgb, alpha
    raise AssertionError(f"no plot-layer image in the PDF ({len(images)} images)")


# One budget per browser probe: every phase draws on the same deadline, so a
# chart that never mounts fails within this bound instead of stacking a fresh
# timeout per phase.
PROBE_BUDGET_S = 90.0


@contextlib.contextmanager
def _browser() -> Iterator[ChromiumSession]:
    chromium = find_chromium()
    if chromium is None:
        if os.environ.get("XY_REQUIRE_BROWSER"):
            pytest.fail("XY_REQUIRE_BROWSER is set but no Chromium was found")
        pytest.skip("Chromium unavailable")
    try:
        # Like every other CI browser harness (scripts/*_smoke.py): CI runs
        # Chromium in a container where its sandbox cannot start.
        session = ChromiumSession(chromium, gl="software", sandbox=False)
    except ChromiumError as exc:
        if os.environ.get("XY_REQUIRE_BROWSER"):
            raise
        pytest.skip(f"headless Chromium could not be launched: {exc}")
    with session as s:
        yield s


def _remaining(deadline: float) -> float:
    left = deadline - time.monotonic()
    if left <= 0:
        raise AssertionError(f"browser probe exceeded its {PROBE_BUDGET_S:.0f}s budget")
    return left


def _print(html: str, *, ready: str = "true") -> tuple[bytes, dict]:
    deadline = time.monotonic() + PROBE_BUDGET_S
    with _browser() as s:
        _target, sid, page = s._page_session(html, _remaining(deadline))
        s._call(
            "Emulation.setDeviceMetricsOverride",
            {"width": 900, "height": 600, "deviceScaleFactor": 1, "mobile": False},
            session_id=sid,
            timeout_s=_remaining(deadline),
        )
        s._navigate_and_settle(sid, page, _remaining(deadline))
        wait_ms = int(_remaining(deadline) * 1000)
        s._call(
            "Runtime.evaluate",
            {
                "expression": (
                    f"new Promise((ok, fail) => {{ const end = Date.now() + {wait_ms};"
                    f" const t = () => ({ready}) ? ok()"
                    " : Date.now() > end ? fail(new Error('chart never mounted'))"
                    " : setTimeout(t, 20); t(); })"
                ),
                "awaitPromise": True,
            },
            session_id=sid,
            timeout_s=_remaining(deadline),
        )
        before = _evaluate(s, sid, _CANVAS_STATE, deadline)
        printed = s._call(
            "Page.printToPDF",
            {"printBackground": True, "paperWidth": 8.5, "paperHeight": 5},
            session_id=sid,
            timeout_s=_remaining(deadline),
        )
        after = _evaluate(s, sid, _CANVAS_STATE, deadline)
    return base64.b64decode(printed["data"]), {"before": before, "after": after}


_CANVAS_STATE = """JSON.stringify((() => {
  const c = document.querySelector('canvas[data-xy-slot="canvas"]');
  return { cssWidth: parseFloat(c.style.width), width: c.width, dpr: window.devicePixelRatio,
           mode: c.dataset.xyGlHost || 'native' };
})())"""


def _evaluate(session, sid, expression, deadline):
    reply = session._call(
        "Runtime.evaluate",
        {"expression": expression, "returnByValue": True},
        session_id=sid,
        timeout_s=_remaining(deadline),
    )
    return json.loads(reply["result"]["value"])


def _assert_printed(pdf: bytes, state: dict) -> None:
    assert pdf.startswith(b"%PDF-")
    # The root cause of blank prints: a recorded whole-canvas clear becomes an
    # inverted-alpha soft mask over everything painted beneath the canvas.
    assert b"{1 exch sub}" not in pdf
    css_width = int(state["before"]["cssWidth"])
    scale, rgb, alpha = _plot_image(pdf, css_width)
    assert scale == 4  # sharp, and a power of two (exact scale on paper)
    opaque = alpha > 128
    green = (
        (np.abs(rgb[..., 0].astype(int) - GREEN[0]) < 40)
        & (np.abs(rgb[..., 1].astype(int) - GREEN[1]) < 40)
        & (np.abs(rgb[..., 2].astype(int) - GREEN[2]) < 40)
        & opaque
    )
    assert green.sum() > 2000  # the markers, at 16x the pixel area
    # afterprint restores the screen resolution.
    after = state["after"]
    assert after["width"] == round(after["cssWidth"] * after["dpr"])


@pytest.mark.parametrize("mode", ["shared", "native"])
def test_printing_a_page_embeds_sharp_non_blank_charts(mode):
    html = _chart().to_html()
    if mode == "native":
        html = html.replace("<head>", "<head><script>window.XY_SHARED_WEBGL=false</script>", 1)
    pdf, state = _print(html)
    assert state["before"]["mode"] == mode
    _assert_printed(pdf, state)


def test_printing_works_with_the_reflex_adapter_client():
    """The Reflex adapter links ``xy/static/index.js`` (ESM) and mounts with
    ``renderStandalone``; print the same chart through exactly that path."""
    spec, blob = _chart().figure().build_payload()
    source = (STATIC / "index.js").read_text(encoding="utf-8")
    html = f"""<!doctype html><html><head><meta charset="utf-8"></head><body>
<div id="chart"></div>
<script>
(async () => {{
  const url = URL.createObjectURL(new Blob([{json.dumps(source)}], {{ type: "text/javascript" }}));
  const client = await import(url);
  const bytes = Uint8Array.from(atob("{base64.b64encode(blob).decode()}"), (c) => c.charCodeAt(0));
  window.__view = client.renderStandalone(document.getElementById("chart"), {json.dumps(spec)}, bytes.buffer);
}})();
</script></body></html>"""
    pdf, state = _print(html, ready="window.__view")
    _assert_printed(pdf, state)


def test_link_hover_reports_the_link_row():
    html = (
        _chart()
        .to_html()
        .replace(
            'xy.renderStandalone(document.getElementById("chart"), spec, buf);',
            'window.__view = xy.renderStandalone(document.getElementById("chart"), spec, buf);',
            1,
        )
    )
    deadline = time.monotonic() + PROBE_BUDGET_S
    with _browser() as s:
        _target, sid, page = s._page_session(html, _remaining(deadline))
        s._navigate_and_settle(sid, page, _remaining(deadline))
        result = _evaluate(
            s,
            sid,
            """JSON.stringify((() => {
  const view = window.__view;
  const g = view.gpuTraces.find((t) => t.trace.kind === "links");
  const steps = g._linkSteps;
  // The middle chord of the only link, projected to CSS pixels.
  const mid = Math.floor(steps / 2);
  const [[x0, y0], [x1, y1]] = view._projectSegmentEndpoints(g, g._segmentCpu, mid, view._polarGeometry());
  const hit = view._segmentHover(g, (x0 + x1) / 2 - view.plot.x, (y0 + y1) / 2 - view.plot.y, 4);
  return { steps, n: g.n, index: hit && hit.index, rows: g._cpu.x.length };
})())""",
            deadline,
        )
    assert result["n"] == result["steps"] == xy._linkgeom.LINK_STEPS
    assert result["rows"] == 1
    assert result["index"] == 0


def test_link_category_toggle_hides_links_and_dashes_restart_per_link():
    """A categorical link legend row hides its links (rows, not chords), hover
    still names the shipped row, and each link's dash starts at its own
    start even where links share an endpoint."""
    chart = xy.links_chart(
        xy.links(
            [0.0, 1.0, 2.0],
            [0.0, 1.0, 0.0],
            [1.0, 2.0, 3.0],
            [1.0, 0.0, 1.0],
            color=["keep", "drop", "keep"],
            width=[2.0, 3.0, 4.0],
            dash=[6, 3],
        ),
        xy.legend(),
        width=480,
        height=300,
    )
    html = chart.to_html().replace(
        'xy.renderStandalone(document.getElementById("chart"), spec, buf);',
        'window.__view = xy.renderStandalone(document.getElementById("chart"), spec, buf);',
        1,
    )
    deadline = time.monotonic() + PROBE_BUDGET_S
    with _browser() as s:
        _target, sid, page = s._page_session(html, _remaining(deadline))
        s._navigate_and_settle(sid, page, _remaining(deadline))
        result = _evaluate(
            s,
            sid,
            """JSON.stringify((() => {
  const view = window.__view;
  const ti = view.gpuTraces.findIndex((t) => t.trace.kind === "links");
  const g = view.gpuTraces[ti];
  const steps = g._linkSteps;
  view._drawNow();
  const dashStarts = [0, 1, 2].map((r) => g._segmentDashOffsets[r * steps]);
  const drop = g.trace.color.categories.indexOf("drop");
  view._legendOffCats.set(ti, new Set([drop]));
  view._applyCategoryVisibility(ti);
  view._drawNow();
  // Hover the middle chord of the LAST surviving link (shipped row 2).
  const mid = steps + Math.floor(steps / 2);
  const [[x0, y0], [x1, y1]] = view._projectSegmentEndpoints(g, g._segmentCpu, mid, view._polarGeometry());
  const hit = view._segmentHover(g, (x0 + x1) / 2 - view.plot.x, (y0 + y1) / 2 - view.plot.y, 4);
  const filtered = g.n;
  view._legendOffCats.get(ti).clear();
  view._applyCategoryVisibility(ti);
  const restored = g.n;
  // A dpr change after a restore, then another hide/restore: the saved full
  // copy must not share the live array, or the widths scale twice.
  const width0 = g._cpuStyle[2];
  view.dpr *= 2;
  view._rescaleDprBakedBuffers();
  view._legendOffCats.get(ti).add(drop);
  view._applyCategoryVisibility(ti);
  view._legendOffCats.get(ti).clear();
  view._applyCategoryVisibility(ti);
  const widthRatio = g._cpuStyle[2] / width0;
  return { steps, dashStarts, filtered, hit: hit && hit.index, restored, widthRatio };
})())""",
            deadline,
        )
    steps = result["steps"]
    assert result["dashStarts"] == [0, 0, 0]
    assert result["filtered"] == 2 * steps  # the "drop" link is gone
    assert result["hit"] == 2
    assert result["restored"] == 3 * steps
    assert result["widthRatio"] == pytest.approx(2.0)


def test_printing_a_category_filtered_scatter_keeps_its_full_style_mirror():
    """A filtered scatter's `_cpuStyle` holds every row while the GPU buffer
    holds the visible ones. Printing must scale that full mirror in place (not
    replace it with the visible readback), and leaving print must bring the
    GPU rows back to screen scale."""
    chart = xy.scatter_chart(
        xy.scatter(
            [0.0, 1.0, 2.0, 3.0],
            [0.0, 1.0, 0.0, 1.0],
            color=["a", "b", "a", "b"],
            stroke="#000",
            stroke_width=[1.0, 2.0, 3.0, 4.0],
            size=12,
        ),
        xy.legend(),
        width=480,
        height=300,
    )
    html = chart.to_html().replace(
        'xy.renderStandalone(document.getElementById("chart"), spec, buf);',
        'window.__view = xy.renderStandalone(document.getElementById("chart"), spec, buf);',
        1,
    )
    deadline = time.monotonic() + PROBE_BUDGET_S
    with _browser() as s:
        _target, sid, page = s._page_session(html, _remaining(deadline))
        s._navigate_and_settle(sid, page, _remaining(deadline))
        result = _evaluate(
            s,
            sid,
            """JSON.stringify((() => {
  const view = window.__view;
  const ti = view.gpuTraces.findIndex((t) => t.trace.kind === "scatter");
  const g = view.gpuTraces[ti];
  const widths = (arr) => Array.from(arr).filter((_, i) => i % 4 === 2);
  const gpu = () => {
    const gl = view.gl;
    const out = new Float32Array(g.n * 4);
    gl.bindBuffer(gl.ARRAY_BUFFER, g.styleBuf);
    gl.getBufferSubData(gl.ARRAY_BUFFER, 0, out);
    return widths(out);
  };
  const b = g.trace.color.categories.indexOf("b");
  view._legendOffCats.set(ti, new Set([b]));
  view._applyCategoryVisibility(ti);
  const filteredN = g.n;
  const before = widths(g._cpuStyle);
  const gpuBefore = gpu();
  view._enterPrint();
  const printDpr = view.dpr;
  const gpuPrint = gpu();
  view._leavePrint();
  const gpuAfter = gpu();
  view._legendOffCats.get(ti).clear();
  view._applyCategoryVisibility(ti);
  return { filteredN, before, gpuBefore, printDpr, screenDpr: view.dpr, gpuPrint, gpuAfter,
           after: widths(g._cpuStyle), restoredGpu: gpu() };
})())""",
            deadline,
        )
    assert result["filteredN"] == 2  # the filter really dropped category "b"
    assert result["printDpr"] > result["screenDpr"]
    factor = result["printDpr"] / result["screenDpr"]
    assert len(result["before"]) == 4  # the full mirror, not the 2 visible rows
    assert result["gpuPrint"] == pytest.approx([w * factor for w in result["gpuBefore"]])
    assert result["gpuAfter"] == pytest.approx(result["gpuBefore"])
    assert result["after"] == pytest.approx(result["before"])
    assert result["restoredGpu"] == pytest.approx(result["before"])


def test_native_print_refreshes_snapshot_after_theme_change():
    html = (
        _chart()
        .to_html()
        .replace("<head>", "<head><script>window.XY_SHARED_WEBGL=false</script>", 1)
        .replace(
            'xy.renderStandalone(document.getElementById("chart"), spec, buf);',
            'window.__view = xy.renderStandalone(document.getElementById("chart"), spec, buf);',
            1,
        )
    )
    deadline = time.monotonic() + PROBE_BUDGET_S
    with _browser() as s:
        _target, sid, page = s._page_session(html, _remaining(deadline))
        s._navigate_and_settle(sid, page, _remaining(deadline))
        result = _evaluate(
            s,
            sid,
            """JSON.stringify((() => {
  const v = window.__view;
  v._enterPrint();
  const snapshot = () => document.querySelector('[data-xy-print-snapshot]');
  const first = snapshot();
  first.getContext('2d').clearRect(0, 0, first.width, first.height);
  first.style.left = '-100px';
  v.refreshTheme();
  const snap = snapshot();
  const pixels = snap.getContext('2d').getImageData(0, 0, snap.width, snap.height).data;
  const aligned = snap.style.left === v.canvas.style.left && snap.width === v.canvas.width;
  const visible = getComputedStyle(snap).visibility === 'visible';
  v._leavePrint();
  return { aligned, visible, painted: pixels.some(Boolean), removed: !snapshot() };
})())""",
            deadline,
        )
    assert all(result.values()), result
