"""Shared-axis tooltip (`xy.tooltip(mode="x")`, interaction spec §7.3).

Recharts' axis tooltip and Plotly's `hovermode="x unified"`: the pointer's
position along the band axis alone selects the data, the perpendicular
position is ignored, every series' point at that coordinate is listed with a
cursor line and an active dot, and the band boundary is halfway between
adjacent points. Browser probes drive the real client; they skip (never
fail) without Chromium, like the repo's others.
"""

from __future__ import annotations

import base64
import datetime as dt
import json
import sys
import tempfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import numpy as np
import pytest

from conftest import probe_document, run_browser_probe

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "python"))

import xy  # noqa: E402
from xy.export import find_chromium  # noqa: E402

PAGES = ["Page A", "Page B", "Page C", "Page D", "Page E", "Page F", "Page G"]
PV = [2400.0, 1398.0, 9800.0, 3908.0, 4800.0, 3800.0, 4300.0]
UV = [4000.0, 3000.0, 2000.0, 2780.0, 1890.0, 2390.0, 3490.0]


def test_tooltip_mode_option() -> None:
    """`mode` rides the wire only when it is not `"nearest"`, so a chart that
    resolves to nearest keeps a byte-identical spec."""

    def wire(chart):
        return chart.figure().build_payload()[0].get("tooltip") or {}

    chart = xy.line_chart(xy.line(PAGES, PV, name="pv"), xy.tooltip(mode="x"))
    assert wire(chart)["mode"] == "x"
    chart = xy.line_chart(xy.line(PAGES, PV, name="pv"), xy.tooltip(mode="y"))
    assert wire(chart)["mode"] == "y"
    explicit = xy.line_chart(xy.line(PAGES, PV, name="pv"), xy.tooltip(mode="nearest"))
    assert "mode" not in wire(explicit)
    scatter = xy.scatter_chart(xy.scatter(PAGES, PV, name="pv"), xy.tooltip())
    assert "mode" not in wire(scatter)
    with pytest.raises(ValueError, match="tooltip mode must be one of"):
        xy.tooltip(mode="unified")
    # Public dataclass: the new field appends after the released order, unset.
    assert xy.Tooltip(True, None, None, {}, None, {}, None, {}).mode is None
    # A direct dataclass edit is re-validated at build.
    node = xy.tooltip()
    node.mode = "diagonal"
    with pytest.raises(ValueError, match="tooltip mode must be one of"):
        xy.line_chart(xy.line(PAGES, PV, name="pv"), node).figure()


@pytest.mark.parametrize("make_chart", [xy.line_chart, xy.area_chart])
def test_line_and_area_charts_default_to_the_x_band(make_chart) -> None:
    """Unset, line and area charts use the shared-x band, as Plotly's line
    charts use `"x unified"`; with or without a tooltip child."""
    mark = xy.line if make_chart is xy.line_chart else xy.area
    for children in ((), (xy.tooltip(),), (xy.tooltip(title="{x}", fields=["y"]),)):
        chart = make_chart(mark(PAGES, PV, name="pv"), *children)
        assert chart.figure().build_payload()[0]["tooltip"]["mode"] == "x"


def test_custom_render_and_other_charts_keep_nearest_by_default() -> None:
    """A custom `render` describes one hovered row, so it keeps nearest unless
    the mode is set; every other chart kind defaults to nearest."""

    def mode(chart):
        return (chart.figure().build_payload()[0].get("tooltip") or {}).get("mode")

    assert mode(xy.line_chart(xy.line(PAGES, PV), xy.tooltip(render=object()))) is None
    assert mode(xy.line_chart(xy.line(PAGES, PV), xy.tooltip(render=object(), mode="x"))) == "x"
    assert mode(xy.scatter_chart(xy.scatter(PAGES, PV))) is None
    assert mode(xy.bar_chart(xy.bar(PAGES, PV))) is None
    assert mode(xy.chart(xy.line(PAGES, PV))) is None
    # Polar has no band axis: the client would fall back to nearest anyway.
    assert mode(xy.line_chart(xy.line([0.0, 1.0, 2.0], [1.0, 2.0, 3.0]), coords="polar")) is None


def test_tooltip_cursor_is_a_public_dom_slot() -> None:
    assert "tooltip_cursor" in xy.CHART_DOM_SLOTS


_BAND_PROBE = """
<script>
(async () => {
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  try {
    const view = window.__fcProbeView;
    if (!view) throw new Error("no probe view captured");
    view._drawNow();
    view._raf = null;
    const sent = [];
    view.comm = { send: (m) => sent.push(m) };
    const hovers = [];
    document.addEventListener("xy:hover", (e) => hovers.push(e.detail));
    for (let i = 0; i < 200 && !view.gpuTraces[0]._cpu; i++) await sleep(25);
    const rect = view.canvas.getBoundingClientRect();
    const g = view.gpuTraces[0];
    // Category positions are label indices: Page B is 1, Page C is 2.
    const [bx] = view._projectDataPoint(g.xAxis, g.yAxis, 1, 0);
    const [cx] = view._projectDataPoint(g.xAxis, g.yAxis, 2, 0);
    const bCss = bx - view.plot.x;
    const midCss = (bx + cx) / 2 - view.plot.x;
    const hover = (x, y) => view._hover({ clientX: rect.left + x, clientY: rect.top + y });
    const tip = view.tooltip;
    const cursor = () => view.root.querySelector('[data-xy-slot="tooltip_cursor"]');
    const state = () => ({
      shown: tip.style.display === "block",
      title: tip.querySelector('[data-xy-slot="tooltip_title"]')?.textContent ?? null,
      rows: [...tip.querySelectorAll('[data-xy-slot="tooltip_row"]')].map((r) => r.textContent),
      labelColors: [...tip.querySelectorAll('[data-xy-slot="tooltip_label"]')].map((l) => l.style.color),
      targets: (view._hoverTargets || []).length,
      cursorShown: !!cursor() && cursor().style.display === "block",
      cursorLeft: cursor() ? parseFloat(cursor().style.left) : null,
      cursorHeight: cursor() ? parseFloat(cursor().style.height) : null,
      tipLeft: parseFloat(tip.style.left),
    });

    // Active dots are measured on the presented 2D canvas, not with
    // readPixels on the shared GL context: count series-coloured pixels in a
    // window around each series' Page B point before and after the hover.
    const dpr = view.dpr;
    const snap = () => {
      const c = document.createElement("canvas");
      c.width = view.canvas.width; c.height = view.canvas.height;
      const ctx = c.getContext("2d"); ctx.drawImage(view.canvas, 0, 0); return ctx;
    };
    const near = (ctx, x, y, rgb) => {
      const d = ctx.getImageData(Math.round(x - 14), Math.round(y - 14), 28, 28).data;
      let n = 0;
      for (let i = 0; i < d.length; i += 4) {
        if (d[i + 3] > 0 && Math.abs(d[i] - rgb[0]) < 40 && Math.abs(d[i + 1] - rgb[1]) < 40 && Math.abs(d[i + 2] - rgb[2]) < 40) n++;
      }
      return n;
    };
    const [, pvY] = view._projectDataPoint(g.xAxis, g.yAxis, 1, 1398);
    const [, uvY] = view._projectDataPoint(g.xAxis, g.yAxis, 1, 3000);
    const dotPx = (bx - view.plot.x) * dpr, pvPx = (pvY - view.plot.y) * dpr, uvPx = (uvY - view.plot.y) * dpr;
    view._drawNow();
    const base = snap();
    const dotsBefore = [near(base, dotPx, pvPx, [136, 132, 216]), near(base, dotPx, uvPx, [130, 202, 157])];

    // Far above every point, horizontally aligned with Page B: the whole
    // plot height is the hit target.
    hover(bCss, 4);
    view._drawNow();
    const lit = snap();
    const dotsAfter = [near(lit, dotPx, pvPx, [136, 132, 216]), near(lit, dotPx, uvPx, [130, 202, 157])];
    const aboveB = { ...state(), anchorLeft: bx, plotH: view.plot.h, dotsBefore, dotsAfter };
    const picksAfterB = sent.filter((m) => m.type === "pick").map((m) => [m.trace, m.index]);
    const loudPicksAfterB = sent.filter((m) => m.type === "pick" && m.silent !== true).length;
    // Same band, lower and slightly right: content stays, tooltip follows.
    hover(bCss + 3, view.plot.h - 4);
    const sameBand = state();
    const picksAfterSame = sent.filter((m) => m.type === "pick").length;
    // Two pixels past the midpoint toward Page C: the band switches.
    hover(midCss + 2, 4);
    const pastMid = state();
    // Two pixels before the midpoint: back to Page B.
    hover(midCss - 2, view.plot.h / 2);
    const beforeMid = state();
    // Outside the plot: everything hides.
    hover(-20, 4);
    const outside = state();
    // Legend-hide uv: the band lists only pv.
    const legendRows = [...document.querySelectorAll('[data-xy-slot="legend_item"]')];
    legendRows.find((r) => r.textContent === "uv").dispatchEvent(new MouseEvent("click"));
    hover(bCss, 4);
    const uvHidden = state();
    document.body.setAttribute("data-xy-bandtip", JSON.stringify({
      aboveB, sameBand, pastMid, beforeMid, outside, uvHidden,
      picksAfterB, loudPicksAfterB, picksAfterSame,
      hoverPoints: hovers.map((h) => [(h.points || []).length, h.trace, h.index, h.row && h.row.x]),
    }));
  } catch (err) {
    document.body.setAttribute("data-xy-bandtip-error", String((err && err.stack) || err));
  }
})();
</script>
"""


def _recharts_chart(**tooltip):
    return xy.line_chart(
        xy.line(PAGES, PV, name="pv", color="#8884d8", width=2),
        xy.line(PAGES, UV, name="uv", color="#82ca9d", width=2),
        xy.tooltip(**tooltip),
        xy.legend(),
        # DOM hover events are opt-in (interaction spec §2); the probe asserts
        # their payload.
        xy.interaction_config(hover=True),
        width=640,
        height=360,
    )


def test_browser_x_band_selects_by_horizontal_position_only() -> None:
    chromium = find_chromium()
    if not chromium:
        pytest.skip("no chromium available for the band tooltip probe")
    document = probe_document(_recharts_chart(mode="x"), _BAND_PROBE)
    with tempfile.TemporaryDirectory() as td:
        payload = run_browser_probe(
            chromium, document, Path(td) / "band.html", "data-xy-bandtip", label="x band"
        )

    s = payload["aboveB"]
    assert s["shown"] is True and s["title"] == "Page B", s
    assert s["rows"] == ["pv1398", "uv3000"], s  # label + value text nodes
    assert s["targets"] == 2, s
    # Series names carry their series colour as the swatch.
    assert s["labelColors"] == ["rgb(136, 132, 216)", "rgb(130, 202, 157)"], s
    # The cursor spans the plot at Page B's projected x.
    assert s["cursorShown"] is True, s
    assert abs(s["cursorLeft"] - s["anchorLeft"]) <= 0.5, s
    assert abs(s["cursorHeight"] - s["plotH"]) <= 0.5, s
    # Every series in the band gets an active dot in its own colour: the
    # series-coloured pixel count around each Page B point grows well past
    # what the 2 px line alone contributes.
    for before, after in zip(s["dotsBefore"], s["dotsAfter"], strict=True):
        # Threshold sized for a DPR-1 headless run (a 9 px dot over a 2 px line).
        assert after > before + 30, (s["dotsBefore"], s["dotsAfter"])
    # One exact pick per series in the band.
    assert sorted(payload["picksAfterB"]) == [[0, 1], [1, 1]], payload["picksAfterB"]
    # Only the primary pick may fire Python's on_hover; the rest are silent.
    assert payload["loudPicksAfterB"] == 1, payload["loudPicksAfterB"]

    # Moving inside the same band re-places the tooltip and sends nothing new.
    t = payload["sameBand"]
    assert t["title"] == "Page B" and t["rows"] == s["rows"], t
    assert t["tipLeft"] != s["tipLeft"], (t["tipLeft"], s["tipLeft"])
    assert payload["picksAfterSame"] == 2, payload["picksAfterSame"]

    # The boundary is halfway between adjacent points.
    assert payload["pastMid"]["title"] == "Page C", payload["pastMid"]
    assert payload["pastMid"]["rows"] == ["pv9800", "uv2000"], payload["pastMid"]
    assert payload["beforeMid"]["title"] == "Page B", payload["beforeMid"]

    o = payload["outside"]
    assert o["shown"] is False and o["cursorShown"] is False and o["targets"] == 0, o

    h = payload["uvHidden"]
    assert h["rows"] == ["pv1398"] and h["targets"] == 1, h

    # xy:hover carries every series in the band; the first is primary.
    assert payload["hoverPoints"][0] == [2, 0, 1, "Page B"], payload["hoverPoints"]
    assert payload["hoverPoints"][-1] == [1, 0, 1, "Page B"], payload["hoverPoints"]


_NEAREST_PROBE = """
<script>
(async () => {
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  try {
    const view = window.__fcProbeView;
    view._drawNow();
    view._raf = null;
    view.comm = { send: () => {} };
    for (let i = 0; i < 200 && !view.gpuTraces[0]._cpu; i++) await sleep(25);
    const rect = view.canvas.getBoundingClientRect();
    const g = view.gpuTraces[0];
    const [bx] = view._projectDataPoint(g.xAxis, g.yAxis, 1, 0);
    view._hover({ clientX: rect.left + bx - view.plot.x, clientY: rect.top + 4 });
    document.body.setAttribute("data-xy-nearest", JSON.stringify({
      shown: view.tooltip.style.display === "block",
      cursor: !!view.root.querySelector('[data-xy-slot="tooltip_cursor"]'),
      targets: (view._hoverTargets || []).length,
    }));
  } catch (err) {
    document.body.setAttribute("data-xy-nearest-error", String((err && err.stack) || err));
  }
})();
</script>
"""


@pytest.mark.parametrize(
    ("tooltip", "expected"),
    [
        # Nearest is unchanged: far above the points there is no tooltip and
        # no cursor element is ever created.
        ({"mode": "nearest"}, {"shown": False, "cursor": False, "targets": 0}),
        # Unset, a line chart is a shared-x band: the same pointer lists both
        # series with a cursor line.
        ({}, {"shown": True, "cursor": True, "targets": 2}),
    ],
    ids=["nearest", "line-chart-default"],
)
def test_browser_pointer_far_above_the_points(tooltip, expected) -> None:
    chromium = find_chromium()
    if not chromium:
        pytest.skip("no chromium available for the nearest tooltip probe")
    document = probe_document(_recharts_chart(**tooltip), _NEAREST_PROBE)
    with tempfile.TemporaryDirectory() as td:
        payload = run_browser_probe(
            chromium, document, Path(td) / "nearest.html", "data-xy-nearest", label="nearest"
        )
    assert payload == expected, payload


_Y_BAND_PROBE = """
<script>
(async () => {
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  try {
    const view = window.__fcProbeView;
    view._drawNow();
    view._raf = null;
    view.comm = { send: () => {} };
    for (let i = 0; i < 200 && !view.gpuTraces[0]._cpu; i++) await sleep(25);
    const rect = view.canvas.getBoundingClientRect();
    const g = view.gpuTraces[0];
    // y = 20 is the second point of both series; hover far to its right.
    const [, py] = view._projectDataPoint(g.xAxis, g.yAxis, 0, 20);
    view._hover({ clientX: rect.left + view.plot.w - 4, clientY: rect.top + py - view.plot.y });
    const tip = view.tooltip;
    const cursor = view.root.querySelector('[data-xy-slot="tooltip_cursor"]');
    document.body.setAttribute("data-xy-yband", JSON.stringify({
      title: tip.querySelector('[data-xy-slot="tooltip_title"]')?.textContent ?? null,
      rows: [...tip.querySelectorAll('[data-xy-slot="tooltip_row"]')].map((r) => r.textContent),
      cursorWidth: cursor ? parseFloat(cursor.style.width) : null,
      cursorTop: cursor ? parseFloat(cursor.style.top) : null,
      anchorTop: py, plotW: view.plot.w,
    }));
  } catch (err) {
    document.body.setAttribute("data-xy-yband-error", String((err && err.stack) || err));
  }
})();
</script>
"""


def test_browser_y_band_selects_by_vertical_position_only() -> None:
    chromium = find_chromium()
    if not chromium:
        pytest.skip("no chromium available for the y band probe")
    ys = [10.0, 20.0, 30.0]
    chart = xy.scatter_chart(
        xy.scatter([1.0, 2.0, 3.0], ys, name="left", size=8),
        xy.scatter([4.0, 5.0, 6.0], ys, name="right", size=8),
        xy.tooltip(mode="y"),
        width=640,
        height=360,
    )
    document = probe_document(chart, _Y_BAND_PROBE)
    with tempfile.TemporaryDirectory() as td:
        payload = run_browser_probe(
            chromium, document, Path(td) / "yband.html", "data-xy-yband", label="y band"
        )
    assert payload["title"] == "20", payload
    assert payload["rows"] == ["left2", "right5"], payload
    assert abs(payload["cursorWidth"] - payload["plotW"]) <= 0.5, payload
    assert abs(payload["cursorTop"] - payload["anchorTop"]) <= 0.5, payload


def test_band_mode_leaves_static_exports_alone() -> None:
    """Tooltips are live-only; the option must not change a byte of the SVG."""
    plain = _recharts_chart().to_svg()
    banded = _recharts_chart(mode="x").to_svg()
    assert plain == banded
    assert np.array_equal(
        np.frombuffer(_recharts_chart().to_png(), dtype=np.uint8),
        np.frombuffer(_recharts_chart(mode="x").to_png(), dtype=np.uint8),
    )


_HOVER_DOT_PROBE = """
<script>
(async () => {
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  try {
    const view = window.__fcProbeView;
    view._drawNow();
    view._raf = null;
    view.comm = { send: () => {} };
    for (let i = 0; i < 200 && !view.gpuTraces[0]._cpu; i++) await sleep(25);
    const rect = view.canvas.getBoundingClientRect();
    const g = view.gpuTraces[0];
    const dpr = view.dpr;
    const [px, py] = view._projectDataPoint(g.xAxis, g.yAxis, 1, 4);
    const cx = (px - view.plot.x) * dpr, cy = (py - view.plot.y) * dpr;
    const snap = () => {
      const c = document.createElement("canvas");
      c.width = view.canvas.width; c.height = view.canvas.height;
      const ctx = c.getContext("2d"); ctx.drawImage(view.canvas, 0, 0); return ctx;
    };
    // The hover highlight paint is dark (rgba(15,23,42,.92)); the marks are not.
    const dark = (ctx) => {
      const d = ctx.getImageData(Math.round(cx - 14), Math.round(cy - 14), 28, 28).data;
      let n = 0;
      for (let i = 0; i < d.length; i += 4) if (d[i + 3] > 0 && d[i] < 70 && d[i + 1] < 70 && d[i + 2] < 90) n++;
      return n;
    };
    view._drawNow();
    const before = dark(snap());
    view._hover({ clientX: rect.left + px - view.plot.x, clientY: rect.top + py - view.plot.y });
    view._drawNow();
    const after = dark(snap());
    document.body.setAttribute("data-xy-hoverdot", JSON.stringify({
      before, after, target: view._hoverTarget ? [view._hoverTarget.trace, view._hoverTarget.index] : null,
    }));
  } catch (err) {
    document.body.setAttribute("data-xy-hoverdot-error", String((err && err.stack) || err));
  }
})();
</script>
"""


def test_browser_nearest_hover_highlight_is_visible() -> None:
    """The hover highlight dot had silently stopped rendering: the full point
    program multiplies fill alpha by the per-item `a_style.x` factor, the
    regular scatter draw now runs through the simpler program that never sets
    that constant attribute, and `_drawHoverPoint` inherited its default of 0.
    The dark highlight paint must actually land on the canvas."""
    chromium = find_chromium()
    if not chromium:
        pytest.skip("no chromium available for the hover dot probe")
    chart = xy.scatter_chart(
        xy.scatter([0.0, 1.0, 2.0, 3.0], [1.0, 4.0, 2.0, 3.0], name="a", color="#8884d8", size=7),
        xy.scatter([0.0, 1.0, 2.0, 3.0], [3.0, 1.0, 4.0, 2.0], name="b", color="#82ca9d", size=7),
        xy.tooltip(),
        width=640,
        height=360,
    )
    document = probe_document(chart, _HOVER_DOT_PROBE)
    with tempfile.TemporaryDirectory() as td:
        payload = run_browser_probe(
            chromium, document, Path(td) / "dot.html", "data-xy-hoverdot", label="hover dot"
        )
    assert payload["target"] == [0, 1], payload
    assert payload["before"] < 10, payload
    assert payload["after"] > payload["before"] + 60, payload


# --- Edge cases (§7.3): the probes below share one helper prelude; each
# reports through `data-xy-bandedge` and drives `view._hover` like the ones
# above.

_EDGE_HELPERS = """
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const view = window.__fcProbeView;
  if (!view) throw new Error("no probe view captured");
  view._drawNow(); view._raf = null;
  const sent = []; view.comm = { send: (m) => sent.push(m) };
  const hovers = []; document.addEventListener("xy:hover", (e) => hovers.push(e.detail));
  for (let i = 0; i < 200 && !view.gpuTraces[0]._cpu; i++) await sleep(25);
  const rect = view.canvas.getBoundingClientRect();
  const g0 = view.gpuTraces[0];
  const proj = (x, y, g = g0) => {
    const [px, py] = view._projectDataPoint(g.xAxis, g.yAxis, x, y);
    return [px - view.plot.x, py - view.plot.y];
  };
  const hover = (x, y) => view._hover({ clientX: rect.left + x, clientY: rect.top + y });
  const tip = view.tooltip;
  const cursor = () => view.root.querySelector('[data-xy-slot="tooltip_cursor"]');
  const state = () => ({
    shown: tip.style.display === "block",
    title: tip.querySelector('[data-xy-slot="tooltip_title"]')?.textContent ?? null,
    rows: [...tip.querySelectorAll('[data-xy-slot="tooltip_row"]')].map((r) => r.textContent),
    targets: (view._hoverTargets || []).length,
    cursorShown: !!cursor() && cursor().style.display === "block",
    cursorLeft: cursor() ? parseFloat(cursor().style.left) : null,
    cursorTop: cursor() ? parseFloat(cursor().style.top) : null,
  });
  const done = (obj) => document.body.setAttribute("data-xy-bandedge", JSON.stringify(obj));
"""


def _edge_probe(body: str) -> str:
    return (
        "<script>(async () => { try {"
        + _EDGE_HELPERS
        + body
        + """
  } catch (err) { document.body.setAttribute("data-xy-bandedge-error", String((err && err.stack) || err)); }
})();</script>"""
    )


def _run_edge(chart, body: str, label: str) -> dict:
    chromium = find_chromium()
    if chromium is None:
        pytest.skip("headless chromium not found")
    document = probe_document(chart, _edge_probe(body))
    with tempfile.TemporaryDirectory() as td:
        return run_browser_probe(
            chromium, document, Path(td) / "edge.html", "data-xy-bandedge", label=label
        )


_CATS = ["A", "B", "C", "D", "E"]
_PV5 = [4.0, 3.0, 5.0, 2.0, 6.0]
_UV5 = [2.0, 5.0, 1.0, 4.0, 3.0]


def test_browser_grouped_bars_form_one_band_per_category() -> None:
    """Recharts' classic case: a grouped BarChart lists every series of the
    category the pointer is over, from any x inside the group, with one cursor
    on the category centre and the category label as the title."""
    chart = xy.bar_chart(
        xy.bar(_CATS, [_PV5, _UV5], series=["pv", "uv"]),
        xy.tooltip(mode="x"),
        xy.interaction_config(hover=True),
        width=640,
        height=360,
    )
    payload = _run_edge(
        chart,
        """
  const [bx] = proj(1, 0);
  const slots = view.gpuTraces.map((g) => g._cpu.x[1] / (g._cpu.xMeta.scale || 1) + g._cpu.xMeta.offset);
  hover(bx, 8); const centre = state();
  hover(bx - 25, 8); const leftSlot = state();
  hover(bx + 25, 8); const rightSlot = state();
  const [cx] = proj(2, 0);
  hover((bx + cx) / 2 + 2, 8); const pastGap = state();
  done({ slots, centre, leftSlot, rightSlot, pastGap, bx, plotX: view.plot.x, hovers: hovers.length,
         picks: sent.filter((m) => m.type === "pick").length });
""",
        "grouped bars band",
    )
    slots = payload["slots"]
    assert slots[0] < 1.0 < slots[1], slots  # the two slots straddle the category
    for key in ("centre", "leftSlot", "rightSlot"):
        s = payload[key]
        assert s["shown"] is True and s["title"] == "B", (key, s)
        assert s["rows"] == ["pv3", "uv5"], (key, s)
        assert s["cursorShown"] is True, (key, s)
        # One cursor on the category centre (root coordinates), whichever slot
        # the pointer is over.
        assert abs(s["cursorLeft"] - (payload["bx"] + payload["plotX"])) < 1.0, (key, s, payload)
    assert payload["pastGap"]["title"] == "C", payload["pastGap"]
    # Three pointer positions in one band: one hover event, one pick per series.
    assert payload["hovers"] == 2 and payload["picks"] == 4, payload


def test_browser_horizontal_bars_band_along_y() -> None:
    chart = xy.bar_chart(
        xy.bar(_CATS, [_PV5, _UV5], series=["pv", "uv"], orientation="horizontal"),
        xy.tooltip(mode="y"),
        xy.interaction_config(hover=True),
        width=640,
        height=360,
    )
    payload = _run_edge(
        chart,
        """
  const [, by] = proj(0, 1); hover(view.plot.w - 8, by); done({ atB: state(), plotY: view.plot.y, by });
""",
        "horizontal bars band",
    )
    s = payload["atB"]
    assert s["shown"] is True and s["title"] == "B" and s["rows"] == ["pv3", "uv5"], s
    assert s["cursorShown"] is True, s
    assert abs(s["cursorTop"] - (payload["by"] + payload["plotY"])) < 1.0, (s, payload)


def test_browser_band_respects_each_series_own_x_grid() -> None:
    """A series with no point at the band coordinate is omitted, not guessed:
    two series on interleaved grids alternate bands at the midpoints."""
    chart = xy.line_chart(
        xy.line([0, 1, 2, 3, 4, 5, 6], [1, 2, 3, 2, 1, 2, 3], name="whole"),
        xy.line([0.5, 1.5, 2.5, 3.5, 4.5, 5.5], [3, 2, 1, 2, 3, 2], name="half"),
        xy.tooltip(mode="x"),
        width=640,
        height=360,
    )
    payload = _run_edge(
        chart,
        """
  const [x2] = proj(2, 0), [x25] = proj(2.5, 0);
  hover(x2 + 1, 8); const at2 = state();
  hover((x2 + x25) / 2 - 0.6, 8); const beforeMid = state();
  hover((x2 + x25) / 2 + 0.6, 8); const pastMid = state();
  done({ at2, beforeMid, pastMid });
""",
        "interleaved grids",
    )
    assert payload["at2"]["rows"] == ["whole3"] and payload["at2"]["title"] == "2", payload
    assert payload["beforeMid"]["rows"] == ["whole3"], payload
    assert payload["pastMid"]["rows"] == ["half1"] and payload["pastMid"]["title"] == "2.5", payload


def test_browser_band_boundary_is_the_axis_midpoint_on_log_scales() -> None:
    chart = xy.line_chart(
        xy.line([1, 10, 100, 1000], [1, 2, 3, 4], name="s"),
        xy.x_axis(type_="log"),
        xy.tooltip(mode="x"),
        width=640,
        height=360,
    )
    payload = _run_edge(
        chart,
        """
  const [logMid] = proj(Math.sqrt(1000), 0), [linMid] = proj(55, 0);
  hover(logMid - 2, 8); const under = state();
  hover(logMid + 2, 8); const over = state();
  hover(linMid, 8); const linear = state();
  done({ under, over, linear });
""",
        "log band boundary",
    )
    assert payload["under"]["title"] == "10", payload
    assert payload["over"]["title"] == "100", payload
    # The linear midpoint (55) is well past the log midpoint: still 100.
    assert payload["linear"]["title"] == "100", payload


def test_browser_hidden_band_tooltip_keeps_the_hover_contract() -> None:
    chart = xy.line_chart(
        xy.line([0, 1, 2], [1, 2, 3], name="a"),
        xy.tooltip(show=False, mode="x"),
        xy.interaction_config(hover=True),
        width=640,
        height=360,
    )
    payload = _run_edge(
        chart,
        """
  const [x1] = proj(1, 0); hover(x1, 8);
  done({ s: state(), hovers: hovers.map((h) => [(h.points || []).length, h.row && h.row.x]),
         picks: sent.filter((m) => m.type === "pick").length });
""",
        "show=False band",
    )
    s = payload["s"]
    assert s["shown"] is False and s["cursorShown"] is False, s
    assert s["targets"] == 1, s  # active dot state stays, like nearest mode
    assert payload["hovers"] == [[1, 1]] and payload["picks"] == 1, payload


def test_browser_band_survives_context_loss_and_destroy() -> None:
    """The band-dot scratch VAO belongs to one GL context: a restore must not
    bind the dead handle (which made the recovery frame fail its error check
    and stranded the chart), and destroy must delete it."""
    chart = xy.line_chart(
        xy.line([0, 1, 2, 3], [1, 2, 3, 4], name="a"),
        xy.line([0, 1, 2, 3], [4, 3, 2, 1], name="b"),
        xy.tooltip(mode="x"),
        width=640,
        height=360,
    )
    payload = _run_edge(
        chart,
        """
  const [x1] = proj(1, 0); hover(x1, 8); view._drawNow();
  const vao = view._bandDotVao;
  const host = view._glHost;
  const ext = (host ? host.gl : view.gl).getExtension("WEBGL_lose_context");
  if (!ext) throw new Error("WEBGL_lose_context unavailable");
  const waitUntil = async (pred, label) => {
    const deadline = performance.now() + 5000;
    while (!pred()) { if (performance.now() > deadline) throw new Error("timeout " + label); await sleep(20); }
  };
  const lc = view._contextLossCount, rc = view._contextRestoreCount;
  ext.loseContext(); await waitUntil(() => view._contextLossCount >= lc + 1, "loss");
  ext.restoreContext();
  await waitUntil(() => view._contextRestoreCount >= rc + 1 && view.canvas.dataset.xyCtx === "live", "restore");
  const restoredTargets = (view._hoverTargets || []).length;
  hover(x1 + 1, 8); view._drawNow();
  const restored = { vaoReplaced: !!view._bandDotVao && view._bandDotVao !== vao, targets: restoredTargets };
  const after = { ...state(), glError: view.gl.getError() };
  view.destroy();
  done({ hadVao: !!vao, restored, after, vaoAfterDestroy: view._bandDotVao });
""",
        "band context loss",
    )
    assert payload["hadVao"] is True, payload
    assert payload["restored"]["targets"] == 0, payload
    assert payload["restored"]["vaoReplaced"] is True, payload
    assert payload["after"]["shown"] is True and payload["after"]["glError"] == 0, payload
    assert payload["after"]["rows"] == ["a2", "b3"], payload
    assert payload["vaoAfterDestroy"] is None, payload


def test_browser_three_grouped_series_snap_to_the_chain_not_the_pointer() -> None:
    """From the gap after a category the pointer is nearer the *previous*
    category's slot of the far series than to this category's; bar series
    snap to the band chain, so all three slots read as one band."""
    chart = xy.bar_chart(
        xy.bar(_CATS, [_PV5, _UV5, [1.0, 2.0, 3.0, 4.0, 5.0]], series=["pv", "uv", "amt"]),
        xy.tooltip(mode="x"),
        width=640,
        height=360,
    )
    payload = _run_edge(
        chart,
        """
  const [bx] = proj(1, 0), [cx] = proj(2, 0);
  hover(bx - 22, 8); const leftSlotB = state();
  hover((bx + cx) / 2 + 2, 8); const gapIntoC = state();
  hover((bx + cx) / 2 - 2, 8); const gapIntoB = state();
  done({ leftSlotB, gapIntoC, gapIntoB, bx, cx, plotX: view.plot.x });
""",
        "three grouped series",
    )
    assert payload["leftSlotB"]["rows"] == ["pv3", "uv5", "amt2"], payload["leftSlotB"]
    assert payload["gapIntoC"]["title"] == "C", payload["gapIntoC"]
    assert payload["gapIntoC"]["rows"] == ["pv5", "uv1", "amt3"], payload["gapIntoC"]
    assert payload["gapIntoB"]["title"] == "B", payload["gapIntoB"]
    assert payload["gapIntoB"]["rows"] == ["pv3", "uv5", "amt2"], payload["gapIntoB"]
    assert abs(payload["gapIntoC"]["cursorLeft"] - (payload["cx"] + payload["plotX"])) < 1.0, (
        payload
    )


def test_browser_bars_join_a_band_a_line_anchors() -> None:
    """A line point can be the candidate nearest the pointer in a category that
    also holds grouped bars. The chain expansion ran only when the ANCHOR was a
    bar, so that band listed the line and dropped every bar beside it."""
    # Four grouped slots: the two inner ones touch at the category centre, so
    # the line's point there beats them on distance and anchors the band, while
    # the OUTER two do not reach the centre at all — without the expansion they
    # fall outside the line's one-pixel footprint and vanish from the tooltip.
    chart = xy.bar_chart(
        xy.bar(
            _CATS,
            [_PV5, _UV5, [1.0, 2.0, 3.0, 4.0, 5.0], [6.0, 1.0, 4.0, 3.0, 2.0]],
            series=["pv", "uv", "amt", "qty"],
        ),
        xy.line(_CATS, [3.5, 4.5, 3.0, 5.0, 2.5], name="trend"),
        xy.tooltip(mode="x"),
        xy.interaction_config(hover=True),
        width=640,
        height=360,
    )
    payload = _run_edge(
        chart,
        """
  // The line's point sits on the category centre, so it is the candidate
  // nearest the pointer there and becomes the anchor.
  const line = view.gpuTraces.find((g) => g.trace.name === "trend");
  const [bx] = proj(1, 0, line);
  hover(bx, 8); const centre = state();
  done({ centre, anchorIsLine: true });
""",
        "line anchor with bars",
    )
    s = payload["centre"]
    assert s["shown"] is True and s["title"] == "B", s
    # Every series of the category, not the line alone.
    assert s["rows"] == ["pv3", "uv5", "amt2", "qty1", "trend4.5"], s
    assert s["targets"] == 5, s


def test_browser_band_scan_skips_legend_hidden_rows() -> None:
    """A category-filtered trace draws a subset: `_visMap` maps drawn instance
    to shipped row while `g.n` counts the drawn ones, so scanning `g.n` rows of
    the CPU column both reads rows the legend hid and misses visible rows past
    that prefix."""
    chart = xy.bar_chart(
        xy.bar(_CATS, [_PV5, _UV5], series=["pv", "uv"]),
        xy.tooltip(mode="x"),
        xy.interaction_config(hover=True),
        width=640,
        height=360,
    )
    payload = _run_edge(
        chart,
        """
  // Stand in for a category filter: draw only the LAST two rows, which a
  // prefix scan of `g.n` can never reach.
  const g = view.gpuTraces[0];
  const n = g._cpu.x.length;
  g._visMap = Int32Array.from([n - 2, n - 1]);
  g.n = 2;
  const target = view._decodeValue(g._cpu.x, g._cpu.xMeta || g.xMeta, n - 1);
  const picked = view._nearestCpuIndexAlong(g, "x", target);
  // ...and a target nearest a hidden row still resolves to a drawn one.
  const hiddenTarget = view._decodeValue(g._cpu.x, g._cpu.xMeta || g.xMeta, 0);
  const pickedForHidden = view._nearestCpuIndexAlong(g, "x", hiddenTarget);
  done({ n, picked, pickedForHidden });
""",
        "band scan visMap",
    )
    n = payload["n"]
    assert payload["picked"] == n - 1, payload
    # Never a hidden row, even when the target sits on one.
    assert payload["pickedForHidden"] in (n - 2, n - 1), payload


def test_browser_band_pick_reply_is_exact_or_nothing() -> None:
    """A band sends one pick per series. A reply the kernel could not resolve
    left the band's rows and cursor on screen; a reply for a series the slot
    does not hold could overwrite the wrong row."""
    payload = _run_edge(
        _recharts_chart(mode="x"),
        """
  const [bx] = proj(1, 0);
  hover(bx, 8);
  const shown = state();
  const picks = sent.filter((m) => m.type === "pick");
  // A reply for a series this slot never asked for is ignored, not applied.
  view._onKernelMsg({
    type: "pick_result", seq: picks[0].seq,
    row: { trace: picks[1].trace, index: picks[0].index, x: 0, y: 12345 },
  });
  const afterMismatch = state();
  // A miss hides the band rather than leaving a stale readout up.
  view._onKernelMsg({ type: "pick_result", seq: picks[1].seq, row: null });
  const afterMiss = state();
  done({ shown, afterMismatch, afterMiss, picks: picks.length });
""",
        "band pick reply",
    )
    assert payload["picks"] == 2, payload
    assert payload["shown"]["rows"] == ["pv1398", "uv3000"], payload["shown"]
    # The mismatched reply changed nothing.
    assert payload["afterMismatch"]["rows"] == payload["shown"]["rows"], payload
    # The miss took the whole band down, cursor included.
    assert payload["afterMiss"]["shown"] is False, payload["afterMiss"]
    assert payload["afterMiss"]["cursorShown"] is False, payload["afterMiss"]


def test_browser_band_reply_names_the_canonical_row() -> None:
    """NaN rows are dropped before shipping (§19), so the kernel answers a pick
    with a canonical row index the shipped one does not equal. The band
    compared the two, discarded every such reply, and so never showed exact
    values or dispatched its `exact: true` hover on a series with a gap."""
    nan = float("nan")
    chart = xy.scatter_chart(
        xy.scatter([0, 1, 2, 3], [5.0, nan, 7.0, 8.0], name="pv"),
        xy.scatter([0, 1, 2, 3], [2.0, 3.0, 4.0, 5.0], name="uv"),
        xy.tooltip(mode="x"),
        xy.interaction_config(hover=True),
        width=640,
        height=360,
    )
    payload = _run_edge(
        chart,
        """
  const [bx] = proj(2, 7);
  hover(bx, 8);
  const picks = sent.filter((m) => m.type === "pick");
  // pv shipped rows 0, 2, 3: its shipped index 1 is canonical row 2.
  view._onKernelMsg({
    type: "pick_result", seq: picks[0].seq,
    row: { trace: picks[0].trace, index: 2, x: 2, y: 7.25 },
  });
  view._onKernelMsg({
    type: "pick_result", seq: picks[1].seq,
    row: { trace: picks[1].trace, index: 2, x: 2, y: 4.5 },
  });
  const exact = hovers.filter((h) => h.exact);
  done({
    picks: picks.map((p) => [p.trace, p.index]),
    rows: state().rows,
    exact: exact.map((h) => [h.row.trace, h.row.index, h.row.y, (h.points || []).length]),
  });
""",
        "band canonical reply",
    )
    assert payload["picks"] == [[0, 1], [1, 2]], payload
    assert payload["rows"] == ["pv7.25", "uv4.5"], payload
    # One exact hover for the band, naming the primary series' canonical row.
    assert payload["exact"] == [[0, 2, 7.25, 2]], payload


def test_browser_band_exact_row_keeps_its_time_precision() -> None:
    """The exact row's canonical index must not be read as a shipped one. The
    default time format measures the hovered point's gap to its neighbours in
    the shipped column; at the canonical index it measured another point's
    hour-wide gaps and the exact title dropped the seconds it had shown."""
    nan = float("nan")
    start = dt.datetime(2026, 1, 1)
    seconds = (0, 600, 2400, 2401, 6000, 9600, 13200, 16800)
    times = [start + dt.timedelta(seconds=s) for s in seconds]
    chart = xy.scatter_chart(
        # Two rows dropped ahead of the pair one second apart.
        xy.scatter(times, [nan, nan, 7.0, 8.0, 9.0, 10.0, 11.0, 12.0], name="pv"),
        xy.scatter(times, [2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0], name="uv"),
        xy.tooltip(mode="x"),
        xy.interaction_config(hover=True),
        width=640,
        height=360,
    )
    payload = _run_edge(
        chart,
        """
  const xAt = (i) => g0._cpu.x[i] / (g0._cpu.xMeta.scale || 1) + g0._cpu.xMeta.offset;
  const [bx] = proj(xAt(0), 7);
  hover(bx, 8);
  const before = state().title;
  const local = view._bandRows[0];
  const picks = sent.filter((m) => m.type === "pick");
  // pv shipped its rows from canonical row 2 on.
  view._onKernelMsg({
    type: "pick_result", seq: picks[0].seq,
    row: { trace: 0, index: picks[0].index + 2, x: xAt(picks[0].index), y: 7, x_kind: local.x_kind },
  });
  done({ pick: [picks[0].trace, picks[0].index < 2], kind: local.x_kind, before, after: state().title });
""",
        "band exact time precision",
    )
    assert payload["pick"] == [0, True], payload
    assert payload["before"] == payload["after"], payload


def test_browser_band_skips_rows_panned_off_the_plot() -> None:
    """A row whose coordinate has left the plot cannot be selected by a pointer
    inside it. The cursor already refuses to draw off-plot, so accepting one
    showed a tooltip for an invisible point with nothing marking where it is."""
    payload = _run_edge(
        _recharts_chart(mode="x"),
        """
  // Pan clear of the data: every category now sits left of the plot, so the
  // nearest row to any in-plot pointer is one that cannot be seen.
  view.view.ranges.x = [20, 24];
  view._drawNow();
  hover(4, 8); const leftEdge = state();
  hover(view.plot.w / 2, 8); const middle = state();
  hover(view.plot.w - 4, 8); const rightEdge = state();
  // Panning back brings the band straight back.
  view.view.ranges.x = [0, 6];
  view._drawNow();
  const [bx] = proj(1, 0);
  hover(bx, 8); const backInView = state();
  done({ leftEdge, middle, rightEdge, backInView });
""",
        "off-plot band rows",
    )
    for key in ("leftEdge", "middle", "rightEdge"):
        s = payload[key]
        # Nothing is selectable, so nothing is shown and no cursor is drawn.
        assert s["shown"] is False, (key, s)
        assert s["targets"] == 0, (key, s)
        assert s["cursorShown"] is False, (key, s)
    # The guard is about visibility, not a permanent refusal.
    back = payload["backInView"]
    assert back["shown"] is True and back["title"] == "Page B", back
    assert back["rows"] == ["pv1398", "uv3000"], back


def test_browser_live_update_drops_the_previous_band(tmp_path) -> None:
    """The band holds GPU trace objects and rows resolved from them, and
    `updatePayload` replaces every one. Left in place, the next draw painted
    active dots and tooltip rows from the retired traces against the new axes."""
    chromium = find_chromium()
    if chromium is None:
        pytest.skip("headless chromium not found")
    next_spec, next_buffer = _recharts_chart(mode="x").figure().build_payload()
    # Same shape, different values: the update replaces the trace objects the
    # live band is holding.
    for trace in next_spec.get("traces", []):
        trace["name"] = f"{trace.get('name', '')}2"
    head = (
        f"<script>const NEXT_SPEC = {json.dumps(next_spec)};"
        f'const NEXT_B64 = "{base64.b64encode(next_buffer).decode("ascii")}";</script>'
    )
    document = probe_document(
        _recharts_chart(mode="x"),
        _edge_probe(
            """
  const decode = (b64) => {
    const binary = atob(b64);
    const out = new Uint8Array(binary.length);
    for (let i = 0; i < binary.length; i++) out[i] = binary.charCodeAt(i);
    return out;
  };
  const [bx] = proj(1, 0);
  hover(bx, 8);
  const before = { ...state(), traces: view._hoverTargets.map((h) => h.g.trace.name) };
  const applied = view.updatePayload(NEXT_SPEC, decode(NEXT_B64));
  const afterUpdate = {
    targets: (view._hoverTargets || []).length,
    rows: view._bandRows,
    key: view._bandKey,
    cursorShown: !!cursor() && cursor().style.display === "block",
  };
  // The draw that used to reach into the retired trace objects.
  if (view._raf) cancelAnimationFrame(view._raf);
  view._raf = null;
  view._drawNow();
  const names = view.gpuTraces.map((g) => g.trace.name);
  done({ before, applied, afterUpdate, names });
"""
        ),
        head=head,
    )
    payload = run_browser_probe(
        chromium,
        document,
        tmp_path / "band_update.html",
        "data-xy-bandedge",
        label="band cleared on updatePayload",
    )

    assert payload["before"]["targets"] == 2, payload["before"]
    assert payload["applied"] is True, payload
    # The traces really were replaced.
    assert payload["names"] == ["pv2", "uv2"], payload
    # And nothing of the old band survived the swap to be drawn against them.
    assert payload["afterUpdate"]["targets"] == 0, payload["afterUpdate"]
    assert payload["afterUpdate"]["rows"] is None, payload["afterUpdate"]
    assert payload["afterUpdate"]["key"] is None, payload["afterUpdate"]
    assert payload["afterUpdate"]["cursorShown"] is False, payload["afterUpdate"]


def test_browser_hidden_tooltip_keeps_its_band_bookkeeping() -> None:
    """`show=False` drops the tooltip element, not the band: the hover event,
    the picks and the active dots still run. Hiding used to dissolve the band
    mid-flight, so a later reply fell into the single-pick handler and
    dispatched an `exact: true` hover carrying one series, not the band."""
    chart = xy.line_chart(
        xy.line(PAGES, PV, name="pv", color="#8884d8", width=2),
        xy.line(PAGES, UV, name="uv", color="#82ca9d", width=2),
        xy.tooltip(mode="x", show=False),
        xy.interaction_config(hover=True),
        width=640,
        height=360,
    )
    payload = _run_edge(
        chart,
        """
  const [bx] = proj(1, 0);
  hover(bx, 8);
  const picks = sent.filter((m) => m.type === "pick");
  const bandPicks = view._bandPicks ? view._bandPicks.size : 0;
  // Replies land one at a time; the first must not dissolve the band.
  view._onKernelMsg({
    type: "pick_result", seq: picks[0].seq,
    row: { trace: picks[0].trace, index: picks[0].index, x: 1, y: 1398 },
  });
  const afterFirst = { targets: (view._hoverTargets || []).length, picks: view._bandPicks.size };
  view._onKernelMsg({
    type: "pick_result", seq: picks[1].seq,
    row: { trace: picks[1].trace, index: picks[1].index, x: 1, y: 3000 },
  });
  const exact = hovers.filter((h) => h.exact);
  done({
    picks: picks.length, bandPicks, afterFirst,
    tooltipShown: tip.style.display === "block",
    exactPointCounts: exact.map((h) => (h.points || []).length),
  });
""",
        "hidden band bookkeeping",
    )
    assert payload["picks"] == 2 and payload["bandPicks"] == 2, payload
    # The band survives the first reply instead of being cleared by the hide.
    assert payload["afterFirst"]["targets"] == 2, payload["afterFirst"]
    assert payload["afterFirst"]["picks"] == 1, payload["afterFirst"]
    # The tooltip element stays hidden throughout.
    assert payload["tooltipShown"] is False, payload
    # Every exact hover describes the whole band, never a lone series.
    assert payload["exactPointCounts"], payload
    assert all(n == 2 for n in payload["exactPointCounts"]), payload


def test_browser_a_clipped_bar_keeps_its_cursor() -> None:
    """A bar joins the band while any part of its footprint overlaps the plot,
    so a bar more than half clipped by the edge is selectable with the centre
    of its footprint — where the cursor goes — outside. The cursor hides on an
    off-plot coordinate, so the two rules disagreed and the tooltip appeared
    with nothing locating the band. It is now drawn on the visible part."""
    chart = xy.bar_chart(
        xy.bar(_CATS, _PV5),
        xy.tooltip(mode="x"),
        xy.interaction_config(hover=True),
        width=640,
        height=360,
    )
    payload = _run_edge(
        chart,
        """
  // Creep the left edge of the view across category B's bar until the bar's
  // footprint centre has left the plot while part of the bar is still drawn
  // inside it — the window where it stays selectable but its cursor
  // coordinate does not.
  const span = view.view.ranges.x[1] - view.view.ranges.x[0];
  let atEdge = null, centre = null, steps = 0;
  for (let k = 1; k <= 80; k++) {
    const lo = 1 + (k / 80) * 0.5;
    view.view.ranges.x = [lo, lo + span];
    view._drawNow();
    view._hoverId = -1; view._bandKey = null;
    hover(3, 8);
    const s = state();
    if (!s.shown || s.title !== "B") continue;
    const c = view._bandCursor;
    const [px] = view._projectDataPoint(c.xAxis, c.yAxis, c.x, c.y);
    if (px - view.plot.x >= 0) continue;
    steps = k; atEdge = s; centre = px - view.plot.x;
    break;
  }
  done({ centre, atEdge, steps, plotX: view.plot.x, plotW: view.plot.w });
""",
        "clipped bar cursor",
    )
    # The band's own cursor coordinate really is off-plot, which is what makes
    # this reachable at all.
    assert payload["centre"] is not None and payload["centre"] < 0, payload
    edge = payload["atEdge"]
    assert edge["shown"] is True and edge["title"] == "B", edge
    assert edge["rows"] == ["series 13"], edge
    # Drawn, and inside the plot rather than at the off-plot centre.
    assert edge["cursorShown"] is True, edge
    assert payload["plotX"] <= edge["cursorLeft"] <= payload["plotX"] + payload["plotW"], (
        edge,
        payload,
    )


def test_browser_band_fields_naming_only_the_band_field_leave_names_alone() -> None:
    """`fields=["x"]` asks for the band coordinate and nothing else, which the
    title already carries. Filtering the band field out and then testing the
    remainder for emptiness read that as "no fields configured" and fell back
    to the default y value, ignoring the selection."""
    only_band = _run_edge(
        _recharts_chart(mode="x", fields=["x"]),
        """
  const [bx] = proj(1, 0);
  hover(bx, 8); done(state());
""",
        "band fields x only",
    )
    assert only_band["shown"] is True and only_band["title"] == "Page B", only_band
    # Names alone: no value follows either series name.
    assert only_band["rows"] == ["pv", "uv"], only_band

    # An authored field other than the band's is unaffected, and so is the
    # default when no fields are configured at all.
    other = _run_edge(
        _recharts_chart(mode="x", fields=["y"]),
        """
  const [bx] = proj(1, 0);
  hover(bx, 8); done(state());
""",
        "band fields y",
    )
    assert other["rows"] == ["pv1398", "uv3000"], other


def test_browser_a_lost_context_drops_the_band_too() -> None:
    """`updatePayload` and `_applyAppend` return early when the GL context is
    gone, having already replaced the retained spec and payload. Recovery
    rebuilds every GPU trace from those and touches no hover state, so the band
    outlived the traces it was resolved from across the whole restore."""
    payload = _run_edge(
        _recharts_chart(mode="x"),
        """
  const [bx] = proj(1, 0);
  hover(bx, 8); const before = state();
  // Lose the context, then push an update through the early-return path.
  view._glLost = true;
  const spec = JSON.parse(JSON.stringify(view.spec));
  spec.traces.forEach((t, i) => { t.name = `renamed${i}`; });
  view.updatePayload(spec, new ArrayBuffer(0));
  const after = state();
  done({ before, after, key: view._bandKey ?? null, rowsLeft: (view._bandRows || []).length,
         picks: view._bandPicks ? view._bandPicks.size : 0 });
""",
        "lost context band",
    )
    assert payload["before"]["shown"] is True and payload["before"]["targets"] == 2, payload
    assert payload["after"]["targets"] == 0, payload
    assert payload["after"]["cursorShown"] is False, payload
    assert payload["key"] is None and payload["rowsLeft"] == 0, payload
    assert payload["picks"] == 0, payload


def _band_at_centre(chart, label: str, setup: str = "") -> dict:
    """Hover the middle of the plot and report what the band shows.

    `hover(x, y)` is CANVAS-relative: it sets `clientX = rect.left + x` and
    `_hover` takes `clientX - rect.left` straight back out. Passing plot sizes
    put the pointer `(plot.x, plot.y)` up and left of the plot's centre, which
    is a different band coordinate than the name claims.
    """
    return _run_edge(
        chart,
        setup
        + """
  hover(view.plot.x + view.plot.w / 2, view.plot.y + view.plot.h / 2);
  done({ state: state() });
""",
        label,
    )


def test_browser_a_row_off_plot_on_the_other_axis_leaves_the_band() -> None:
    """The band axis is not the only axis a row can leave.

    `_bandCandidate` bounds its footprint along the band axis, for the reason
    its own comment gives: a coordinate that has left the plot cannot be picked
    by a pointer inside it, and accepting one produces a row for a point with
    nothing on screen marking where it is. The perpendicular axis was never
    asked the same question, so a series pushed out of view by a zoom on *it*
    still reported a value -- 504 while the axis showed 0..5 -- and painted no
    pixel anywhere to locate it. The pointer still ignores that axis when
    choosing the band; visibility is a separate question from selection.
    """
    xs = list(range(10))
    state = _band_at_centre(
        xy.line_chart(
            xy.line(xs, [1.0 + i * 0.1 for i in xs], name="A"),
            xy.line(xs, [500.0 + i for i in xs], name="B"),
            xy.y_axis(domain=(0.0, 5.0)),
            xy.tooltip(mode="x"),
            width=600,
            height=360,
        ),
        "off-plot perpendicular",
    )["state"]
    assert state["shown"] is True, state
    assert [row for row in state["rows"] if row.startswith("B")] == [], state
    assert state["targets"] == 1, state


def test_browser_a_bar_is_a_span_on_whichever_axis_is_perpendicular() -> None:
    """A bar is a span on BOTH its axes, and `mode` decides which is which.

    Across its position axis a bar covers `pos ± width/2`; along its value axis
    it runs from its baseline to its value. Measuring only the second dropped
    every visibly clipped bar whenever the band axis was the value axis --
    `mode="y"` on vertical bars, `mode="x"` on horizontal ones -- because the
    bar was then treated as a bare coordinate on the position axis it actually
    straddles. It is excluded only when the whole span is outside.
    """

    def band(mode, axes, values=(3.0,), xs=(0.0,)):
        return _band_at_centre(
            xy.bar_chart(
                xy.bar(list(xs), list(values), name="v"),
                *axes,
                xy.tooltip(mode=mode),
                width=600,
                height=360,
            ),
            f"bar span {mode}",
        )["state"]

    def rows(*a, **k):
        return band(*a, **k)["rows"]

    # Band axis = value axis, so x is perpendicular. The bar spans -0.4..0.4
    # and the view starts at 0.1: its centre is off-plot, part of it is drawn.
    clipped = (xy.x_axis(domain=(0.1, 3.0)), xy.y_axis(domain=(0.0, 5.0)))
    assert rows("y", clipped) == ["v0"], rows("y", clipped)
    # Same bar, view moved past it entirely.
    gone = (xy.x_axis(domain=(1.0, 3.0)), xy.y_axis(domain=(0.0, 5.0)))
    # Rows alone would pass while the invisible bar stayed an active target.
    away_y = band("y", gone)
    assert away_y["rows"] == [] and away_y["targets"] == 0, away_y
    # Band axis = position axis: the value axis is perpendicular, and a bar
    # whose body crosses the plot with its tip far above stays.
    tall = (xy.y_axis(domain=(0.0, 5.0)),)
    assert rows("x", tall, values=(50.0,)) == ["v50"], rows("x", tall, values=(50.0,))
    # Baseline and value both outside: nothing of it is drawn.
    away = (xy.y_axis(domain=(100.0, 200.0)),)
    away_x = band("x", away, values=(1.0,))
    assert away_x["rows"] == [] and away_x["targets"] == 0, away_x


def test_browser_a_tie_on_the_band_coordinate_prefers_a_drawn_row() -> None:
    """Rows that share a band coordinate are equally "at" it, so the one that
    is drawn wins.

    `_nearestCpuIndexAlong` keeps the first of a tie. Once visibility gates the
    candidate, that arbitrary pick decides whether the series appears at all:
    a point whose twin at the same x is plotted took the series out of the band
    entirely. Only exact ties qualify -- a farther row sits at a different
    coordinate, and §7.3 omits a series with no point at the coordinate rather
    than guessing one.
    """
    chart = xy.scatter_chart(
        xy.scatter([1.0, 1.0, 2.0], [500.0, 2.0, 3.0], name="s"),
        xy.y_axis(domain=(0.0, 5.0)),
        xy.x_axis(domain=(0.5, 2.5)),
        xy.tooltip(mode="x"),
        width=600,
        height=360,
    )
    # Hover x = 1 itself, where the tie is -- not the plot centre, which is a
    # different band coordinate and would pick the lone point at x = 2.
    state = _run_edge(
        chart,
        """
  const g = view.gpuTraces[0];
  const [tx] = view._projectDataPoint(g.xAxis, g.yAxis, 1, 0);
  hover(tx, view.plot.y + view.plot.h / 2);
  done({ state: state() });
""",
        "band coordinate tie",
    )["state"]
    assert state["rows"] == ["s2"], state
    assert state["targets"] == 1, state


def test_browser_the_band_cursor_reprojects_its_footprint_after_a_view_change() -> None:
    """The cursor outlives the view that measured it.

    A clipped bar's cursor is clamped onto the part of its footprint that is
    drawn. That footprint was captured in plot PIXELS at hover time, while
    `_positionTooltipCursor` reprojects the band's `x`/`y` on every draw and the
    band itself is not rebuilt by a pan or zoom. The two drifted apart, so the
    cursor clamped to where the bar used to be: with B's bar panned to span
    -10.1..78.6 against a plot starting at 62, it sat at 73.1 instead of the
    visible edge at 62. Carrying the footprint in data space moves it with the
    point.
    """
    chart = xy.bar_chart(
        xy.bar(_CATS, _PV5),
        xy.tooltip(mode="x"),
        xy.interaction_config(hover=True),
        width=640,
        height=360,
    )
    payload = _run_edge(
        chart,
        """
  const span = view.view.ranges.x[1] - view.view.ranges.x[0];
  const g = view.gpuTraces[0];
  const at = (v) => view._projectDataPoint(g.xAxis, g.yAxis, v, 0)[0];
  // Hover B with its bar fully in view, so the recorded footprint is centred.
  view.view.ranges.x = [0.5, 0.5 + span];
  view._drawNow();
  hover(at(1) - view.plot.x, 8);
  const before = state();
  // Pan until B's bar is clipped and its centre has left the plot. The band
  // survives; only the projection changes, and the draw repositions the cursor.
  view.view.ranges.x = [1.25, 1.25 + span];
  view._drawNow();
  const half = g.width / 2;
  done({
    before, after: state(), centre: at(1),
    barLo: Math.min(at(1 - half), at(1 + half)),
    barHi: Math.max(at(1 - half), at(1 + half)),
    plotX: view.plot.x, plotW: view.plot.w,
  });
""",
        "cursor reprojection",
    )
    before, after = payload["before"], payload["after"]
    assert before["shown"] is True and before["title"] == "B", before
    # The band survives the pan and still draws its cursor.
    assert after["shown"] is True and after["title"] == "B", after
    assert after["cursorShown"] is True, after
    # The bar really is clipped now, which is what makes the clamp bite.
    assert payload["barLo"] < payload["plotX"] < payload["barHi"], payload
    assert payload["centre"] < payload["plotX"], payload
    # The cursor marks the band coordinate clamped into the part of the bar
    # that is drawn -- computed from where the bar is NOW.
    expected = min(
        max(payload["centre"], max(payload["barLo"], payload["plotX"])),
        min(payload["barHi"], payload["plotX"] + payload["plotW"]),
    )
    assert abs(after["cursorLeft"] - expected) < 0.5, (after, expected, payload)


def test_browser_an_animating_bar_is_measured_where_it_is_drawn() -> None:
    """A stacked update animates the baseline, so the band has to read the
    interpolated one.

    `_cpuPointValue` already interpolates the tip; the baseline was read
    settled. Mid-transition a bar is drawn between its old and new span, so a
    bar whose settled span is outside the view while the drawn one crosses it
    vanished from the band while it was plainly on screen.
    """
    chart = xy.bar_chart(
        # A varying `base` ships as a value0 COLUMN rather than a constant,
        # which is what carries an animatable baseline. The two columns are
        # given deliberately different ranges so `value0Meta` and `value1Meta`
        # disagree (offset 0.5 against 10000): decoding the start baseline with
        # the wrong one then lands thousands of units away, which is what makes
        # the metadata mix-up observable rather than a rounding difference.
        xy.bar(["a", "b"], [0.0, 20000.0], base=[0.0, 1.0], name="v"),
        xy.y_axis(domain=(100.0, 200.0)),
        xy.tooltip(mode="x"),
        width=600,
        height=360,
    )
    payload = _run_edge(
        chart,
        """
  // Find the stacked slice that carries an explicit baseline column.
  const g = view.gpuTraces.find((t) => t._cpuBar && t._cpuBar.value0);
  if (!g) { done({ skipped: "no stacked baseline column" }); return; }
  // `_transitionPrevValue0Values` rides the TIP's metadata (the animation
  // writes `encode(value0, newBar.value1Meta)`), so the probe must encode it
  // the same way or it tests the decode against its own assumption.
  const m = g._cpuBar.value1Meta;
  const ym = g._cpu.yMeta || g.yMeta;
  const enc = (v, meta) => (v - meta.offset) * (meta.scale || 1);
  // Settled span is 0..0 -- far below the 100..200 view. Halfway through a
  // transition from a baseline of 300 and a tip of 100 the drawn bar runs
  // 50..150, which crosses the view. Decoded through `value0Meta` instead the
  // start baseline reads -9699.5, the span becomes -4849..50, and the bar
  // misses the view entirely.
  g._transitionPrevValue0Values = new Float32Array([enc(300, m), enc(300, m)]);
  g._transitionPrevYValues = new Float32Array([enc(100, ym), enc(100, ym)]);
  g._transitionPositionProgress = 0.5;
  view._drawNow();
  hover(view.plot.w * 0.25, view.plot.h / 2);
  const drawn = state();
  // With the transition over, the bar really is outside and should go.
  delete g._transitionPrevValue0Values;
  delete g._transitionPrevYValues;
  delete g._transitionPositionProgress;
  view._hoverId = -1; view._bandKey = null;
  view._drawNow();
  hover(view.plot.w * 0.25, view.plot.h / 2);
  done({ drawn, settled: state() });
""",
        "animating baseline",
    )
    if payload.get("skipped"):
        pytest.skip(payload["skipped"])
    assert payload["drawn"]["targets"] == 1, payload
    assert payload["settled"]["targets"] == 0, payload


def test_browser_a_mixed_axis_band_keeps_each_footprint_on_its_own_axis() -> None:
    """A band can hold series bound to different axes, and data values from two
    axes do not share a number line.

    The cursor's footprint is carried in data space so it survives a pan. Taking
    one `min`/`max` across the whole band mixed those scales: with bars at
    `0.6..1.4` on `x` and `60..140` on `x2`, the union is `0.6..140`, a range
    neither bar occupies, and it was then projected through the anchor's axis
    alone. Each slot keeps its own axes and is projected separately.

    This pins the mechanism rather than a moved pixel: the bad union only ever
    widened the span, and a span wider than the plot clamps to the plot, which
    is where a bar clipped at the edge wanted the cursor anyway. No input I
    could build moved it, so the guard is structural.
    """
    chart = xy.bar_chart(
        xy.bar([1.0, 2.0], [3.0, 4.0], name="a", width=0.8),
        xy.bar([100.0, 200.0], [3.0, 4.0], name="b", width=80.0, x_axis="x2"),
        xy.x_axis(domain=(0.6, 2.6)),
        xy.x_axis(id="x2", domain=(60.0, 260.0)),
        xy.tooltip(mode="x"),
        width=640,
        height=360,
    )
    payload = _run_edge(
        chart,
        """
  const g = view.gpuTraces[0];
  const at = (v) => view._projectDataPoint(g.xAxis, g.yAxis, v, 0)[0];
  hover(at(1), 8);
  done({ state: state(), spans: (view._bandCursor || {}).spans || null,
         plotX: view.plot.x, plotW: view.plot.w });
""",
        "mixed axis band",
    )
    assert payload["state"]["shown"] is True, payload
    spans = payload["spans"]
    # Both series really do join one band, on different axes.
    assert spans is not None and len(spans) == 2, payload
    assert {s["xAxis"] for s in spans} == {"x", "x2"}, spans
    # Each carries ITS OWN bounds, in its own axis's units -- not a union.
    by_axis = {s["xAxis"]: (s["lo"], s["hi"]) for s in spans}
    assert by_axis["x"][0] == pytest.approx(0.6) and by_axis["x"][1] == pytest.approx(1.4), spans
    assert by_axis["x2"][0] == pytest.approx(60.0) and by_axis["x2"][1] == pytest.approx(140.0), (
        spans
    )
    # And the cursor still lands inside the plot.
    assert payload["plotX"] <= payload["state"]["cursorLeft"] <= payload["plotX"] + payload["plotW"]


@pytest.mark.parametrize("walk", [False, True], ids=["ramp", "random-walk"])
def test_browser_decimated_band_resolves_canonical_rows(walk: bool, tmp_path: Path) -> None:
    """Farhan's 1M-row repro, including actual kernel replies and a 60-position sweep.

    The tiny HTTP bridge calls the same dispatcher as reflex_xy.inline; no pick
    result is fabricated in JavaScript. Each random walk keeps different M4 x's.
    """
    from xy.channel import handle_message

    chromium = find_chromium()
    if not chromium:
        pytest.skip("no chromium available for the decimated band probe")
    t = np.arange(1_000_000, dtype=float)
    rng = np.random.default_rng(7)
    ys = [rng.standard_normal(len(t)).cumsum() for _ in range(2)] if walk else [t * 2, t * 3]
    chart = xy.line_chart(
        xy.line(t, ys[0], name="a"),
        xy.line(t, ys[1], name="b"),
        xy.tooltip(mode="x", format={"x": ".0f", "y": ".6f"}),
        xy.interaction_config(hover=True),
        width=640,
        height=360,
    )
    fig = chart.figure()
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            message = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append(message)
            reply = handle_message(fig, message)
            data = json.dumps(reply[0]).encode()
            self.send_response(200)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    probe = r"""
<script>
(async () => {
  try {
    const v = window.__fcProbeView;
    v._drawNow();
    const rect = v.canvas.getBoundingClientRect();
    const pending = [];
    const events = [];
    document.addEventListener("xy:hover", e => { if (e.detail.exact) events.push(e.detail); });
    v.comm = { send: m => {
      if (m.type !== "pick") return;
      pending.push(fetch("ENDPOINT", {method: "POST", body: JSON.stringify(m)})
        .then(r => r.json()).then(r => v._onKernelMsg(r, [])));
    }};
    const states = [];
    // Start at the review's 60% repro, then sweep the full visible plot.
    for (const fraction of [0.6, ...Array.from({length: 60}, (_, i) => (i + 0.5) / 60)]) {
      v._hover({clientX: rect.left + fraction * v.plot.w, clientY: rect.top + 4});
      await Promise.all(pending.splice(0));
      states.push({
        rows: v._bandRows,
        title: v.tooltip.querySelector('[data-xy-slot="tooltip_title"]')?.textContent,
        values: [...v.tooltip.querySelectorAll('[data-xy-slot="tooltip_value"]')].map(e => e.textContent),
        dots: v._hoverTargets.map(h => h.exactPoint),
        cursor: parseFloat(v._tooltipCursor.style.left),
        projected: v._bandRows.map(r => v._projectDataPoint("x", "y", r.x, r.y)[0]),
      });
    }
    document.body.setAttribute("data-xy-canonical-band", JSON.stringify({
      states, tiers: v.gpuTraces.map(g => g.tier), exactEvents: events.length,
    }));
  } catch (e) {
    document.body.setAttribute("data-xy-canonical-band-error", String(e.stack || e));
  }
})();
</script>
""".replace("ENDPOINT", f"http://127.0.0.1:{server.server_port}/pick")
    try:
        # Build the kernel figure too: the real host has built its payload before picks.
        fig.build_payload()
        payload = run_browser_probe(
            chromium,
            probe_document(chart, probe).replace(
                "connect-src 'none'", "connect-src http://127.0.0.1:*"
            ),
            tmp_path / "canonical.html",
            "data-xy-canonical-band",
            label="decimated canonical band",
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
    assert payload["tiers"] == ["decimated", "decimated"]
    assert payload["exactEvents"] >= 55  # repeated endpoint bands need no new pick
    assert all(len(state["rows"]) == 2 for state in payload["states"]), [
        len(state["rows"]) for state in payload["states"]
    ]
    for state in payload["states"]:
        assert len(state["rows"]) == 2, state
        assert len(state["values"]) == 2, state
        for i, row in enumerate(state["rows"]):
            assert row["x"] == row["index"]
            assert row["y"] == ys[i][row["index"]]
            assert float(state["values"][i]) == pytest.approx(row["y"], abs=0.000001)
            assert abs(state["projected"][i] - state["cursor"]) < 0.5
            assert state["dots"][i] == {"x": row["x"], "y": row["y"]}
        assert float(state["title"]) == state["rows"][0]["x"]
    assert payload["states"][0]["rows"][0]["index"] > 500_000
    assert all(m["along"] == "x" for m in requests)
    assert any(m["index"] < 10_000 and m["value"] > 500_000 for m in requests)


_EXCLUDED_MARK_PROBE = """
<script>
(async () => {
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  try {
    const view = window.__fcProbeView;
    view._drawNow();
    view._raf = null;
    view.comm = { send: () => {} };
    for (let i = 0; i < 200 && !view.gpuTraces[0]; i++) await sleep(25);
    const rect = view.canvas.getBoundingClientRect();
    view._hover({ clientX: rect.left + view.plot.w * 0.25, clientY: rect.top + view.plot.h * 0.25 });
    document.body.setAttribute("data-xy-excluded", JSON.stringify({
      shown: view.tooltip.style.display === "block",
      text: view.tooltip.textContent,
      targets: (view._hoverTargets || []).length,
    }));
  } catch (err) {
    document.body.setAttribute("data-xy-excluded-error", String((err && err.stack) || err));
  }
})();
</script>
"""


def test_browser_band_mode_keeps_hover_on_marks_that_never_join_a_band() -> None:
    """A heatmap never joins a band (§7.3). With no band at the pointer, hover
    falls through to the mark's own geometry instead of going dark."""
    chromium = find_chromium()
    if not chromium:
        pytest.skip("no chromium available for the excluded-mark probe")
    chart = xy.chart(
        xy.heatmap([[1.0, 2.0], [3.0, 4.0]], name="field"),
        xy.tooltip(mode="x"),
        width=480,
        height=360,
    )
    document = probe_document(chart, _EXCLUDED_MARK_PROBE)
    with tempfile.TemporaryDirectory() as td:
        payload = run_browser_probe(
            chromium, document, Path(td) / "excluded.html", "data-xy-excluded", label="excluded"
        )
    assert payload["shown"] is True and payload["targets"] == 0, payload


_NEAREST_CANONICAL_PROBE = """
<script>
(async () => {
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  try {
    const view = window.__fcProbeView;
    view._drawNow();
    view._raf = null;
    const sent = [];
    view.comm = { send: (m) => sent.push(m) };
    for (let i = 0; i < 200 && !(view.gpuTraces[0] && view.gpuTraces[0]._cpu); i++) await sleep(25);
    const rect = view.canvas.getBoundingClientRect();
    const g = view.gpuTraces[0];
    const [px, py] = view._projectDataPoint(g.xAxis, g.yAxis, 2, 20);
    view._hover({ clientX: rect.left + px - view.plot.x, clientY: rect.top + py - view.plot.y });
    const pick = sent.find((m) => m.type === "pick");
    const before = view.tooltip.textContent;
    // The kernel answers with the canonical row: the NaN row 0 was dropped
    // from the shipped copy, so it is one past the shipped index.
    view._onKernelMsg({ type: "pick_result", seq: pick.seq,
      row: { trace: pick.trace, index: pick.index + 1, x: 2, y: 20 } }, []);
    document.body.setAttribute("data-xy-canonical", JSON.stringify({
      before, after: view.tooltip.textContent, shipped: pick.index,
    }));
  } catch (err) {
    document.body.setAttribute("data-xy-canonical-error", String((err && err.stack) || err));
  }
})();
</script>
"""


def test_browser_nearest_exact_reply_keeps_the_hovered_rows_fields() -> None:
    """The kernel's canonical index can differ from the shipped one (NaN rows
    are dropped before shipping, §19). The reply answers the current hover, so
    fields resolved for the hovered row must survive the exact readout."""
    chromium = find_chromium()
    if not chromium:
        pytest.skip("no chromium available for the canonical-index probe")
    data = {"day": [0, 1, 2, 3], "revenue": [float("nan"), 10.0, 20.0, 30.0]}
    chart = xy.line_chart(
        xy.line(x="day", y="revenue", data=data),
        xy.tooltip(title="{revenue}", mode="nearest"),
        xy.interaction_config(hover=True),
        width=640,
        height=360,
    )
    document = probe_document(chart, _NEAREST_CANONICAL_PROBE)
    with tempfile.TemporaryDirectory() as td:
        payload = run_browser_probe(
            chromium, document, Path(td) / "canonical.html", "data-xy-canonical", label="canonical"
        )
    assert payload == {"before": "20", "after": "20", "shipped": 1}, payload


_MIXED_MARKS_PROBE = """
<script>
(async () => {
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  try {
    const view = window.__fcProbeView;
    view._drawNow();
    view._raf = null;
    view.comm = { send: () => {} };
    for (let i = 0; i < 200 && !(view.gpuTraces.length === 2 && view.gpuTraces.every((g) => g._cpu || g._cpuHeatmap)); i++) await sleep(25);
    const rect = view.canvas.getBoundingClientRect();
    const hover = (px, py) => view._hover({
      clientX: rect.left + px - view.plot.x, clientY: rect.top + py - view.plot.y,
    });
    const read = () => ({
      shown: view.tooltip.style.display === "block",
      targets: (view._hoverTargets || []).length,
      heat: !!(view._hoverTarget && view._hoverTarget.heatmap),
    });
    const hm = view.gpuTraces.find((g) => g.heatmap);
    const h = hm.heatmap;
    const [hx, hy] = view._projectDataPoint(
      hm.xAxis, hm.yAxis, (h.xRange[0] + h.xRange[1]) / 2, (h.yRange[0] + h.yRange[1]) / 2,
    );
    const ln = view.gpuTraces.find((g) => !g.heatmap);
    const [lx, ly] = view._projectDataPoint(ln.xAxis, ln.yAxis, 8, 8);
    hover(lx, ly);
    const band = read();
    hover(hx, hy);
    const onHeat = read();
    hover(lx, ly);
    const backToBand = read();
    document.body.setAttribute("data-xy-mixed", JSON.stringify({ band, onHeat, backToBand }));
  } catch (err) {
    document.body.setAttribute("data-xy-mixed-error", String((err && err.stack) || err));
  }
})();
</script>
"""


def test_browser_excluded_mark_under_the_pointer_wins_over_the_band() -> None:
    """In a chart with a band series and a heatmap, the pointer directly over
    the heatmap gets the heatmap's own readout (§7.3), not the line's band;
    away from it the band comes back."""
    chromium = find_chromium()
    if not chromium:
        pytest.skip("no chromium available for the mixed-marks probe")
    chart = xy.chart(
        xy.heatmap([[1.0, 2.0], [3.0, 4.0]], x=[0.0, 1.0], y=[0.0, 1.0], name="field"),
        xy.line([0.0, 2.0, 4.0, 6.0, 8.0], [0.0, 2.0, 4.0, 6.0, 8.0], name="trend"),
        xy.tooltip(mode="x"),
        width=480,
        height=360,
    )
    document = probe_document(chart, _MIXED_MARKS_PROBE)
    with tempfile.TemporaryDirectory() as td:
        payload = run_browser_probe(
            chromium, document, Path(td) / "mixed.html", "data-xy-mixed", label="mixed"
        )
    assert payload["band"] == {"shown": True, "targets": 1, "heat": False}, payload
    assert payload["onHeat"] == {"shown": True, "targets": 0, "heat": True}, payload
    assert payload["backToBand"] == payload["band"], payload
