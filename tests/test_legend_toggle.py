"""Legend click-to-toggle: kernel state, masked re-aggregation, client hide.

Kernel side (§34 predicate; interaction spec §10): the `legend_toggle`
message records hidden traces/categories on the Trace; `density_view`
re-bins under the mask (bypassing the unfiltered pyramid, tagging the
binning label and the reply's `filter` state), drills ship only visible
rows with canonical `shipped_sel`, selections exclude hidden rows, and
`decimate_view` skips hidden traces.

Client side: clicking a legend row hides the series — direct-tier
categorical traces re-filter their vertex buffers locally from retained
CPU columns (`_visMap` translates picks back to shipped rows), whole
traces skip draw+pick, and the kernel is notified either way. Double-
clicking a row isolates it (Plotly's `legenddoubleclick`): every other
linked row goes hidden, or all come back when it was already alone —
decided against the pre-gesture state, since the burst's first click has
already committed a toggle (`xy.legend(isolate=False)` opts out).

Browser probes skip (never fail) without Chromium, like the repo's others.
"""

from __future__ import annotations

import base64
import json
import sys
import tempfile
from pathlib import Path

import numpy as np
import pytest

from conftest import density_category_chart, probe_document, run_browser_probe

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "python"))

import xy  # noqa: E402
from xy import channel  # noqa: E402
from xy._figure import Figure  # noqa: E402
from xy.export import find_chromium  # noqa: E402


def _density_fig(n: int = 400_000) -> tuple[Figure, np.ndarray]:
    rng = np.random.default_rng(7)
    x = rng.normal(size=n)
    y = rng.normal(size=n)
    cats = np.array(["A", "B", "C"])[rng.integers(0, 3, n)]
    fig = Figure()
    fig.scatter(x, y, color=cats, density=True)
    fig.build_payload()
    return fig, (x, y)


def test_legend_toggle_masks_density_rebin() -> None:
    fig, (x, y) = _density_fig()
    t = fig.traces[0]
    win = (x >= -3) & (x <= 3) & (y >= -3) & (y <= 3)

    base = fig.density_view(0, -3, 3, -3, 3, 512, 384)[0]["traces"][0]
    assert base["visible"] == int(win.sum())
    assert "filter" not in base and "-masked" not in base["binning"]

    reply = channel.handle_message(
        fig, {"type": "legend_toggle", "trace": 0, "category": 1, "hidden": True}
    )
    assert reply is None  # fire-and-forget state sync
    assert t.hidden_categories == {1}

    entry = fig.density_view(0, -3, 3, -3, 3, 512, 384)[0]["traces"][0]
    expect = int((win & (t.color_ch.codes != 1)).sum())
    assert entry["binning"].endswith("-masked")
    assert entry["visible"] == expect
    assert entry["filter"] == {"hidden_categories": [1]}

    # Untoggle restores the unmasked (pyramid-capable) path with no residue.
    channel.handle_message(
        fig, {"type": "legend_toggle", "trace": 0, "category": 1, "hidden": False}
    )
    entry = fig.density_view(0, -3, 3, -3, 3, 512, 384)[0]["traces"][0]
    assert "-masked" not in entry["binning"]
    assert entry["visible"] == int(win.sum())
    assert "filter" not in entry


def test_legend_toggle_drill_ships_only_visible_rows() -> None:
    fig, _ = _density_fig()
    t = fig.traces[0]
    channel.handle_message(
        fig, {"type": "legend_toggle", "trace": 0, "category": 1, "hidden": True}
    )
    entry = fig.density_view(0, -0.02, 0.02, -0.02, 0.02, 512, 384)[0]["traces"][0]
    assert entry["mode"] == "points"
    assert entry["filter"] == {"hidden_categories": [1]}
    # shipped_sel is canonical: the shipped subset must contain no hidden rows,
    # so pick/selection translation stays exact.
    assert len(t.shipped_sel) == entry["visible"]
    assert not np.any(t.color_ch.codes[t.shipped_sel] == 1)


def test_legend_toggle_selection_and_hidden_trace() -> None:
    fig, _ = _density_fig()
    t = fig.traces[0]
    channel.handle_message(
        fig, {"type": "legend_toggle", "trace": 0, "category": 1, "hidden": True}
    )
    sel = fig.select_range(-10, 10, -10, 10)
    assert not np.any(t.color_ch.codes[sel[0]] == 1)
    assert len(sel[0]) == int((t.color_ch.codes != 1).sum())

    channel.handle_message(fig, {"type": "legend_toggle", "trace": 0, "hidden": True})
    assert fig.density_view(0, -3, 3, -3, 3, 512, 384)[0]["traces"] == []
    assert fig.select_range(-10, 10, -10, 10) == {}


def test_legend_toggle_skips_hidden_line_decimation() -> None:
    n = 300_000
    x = np.linspace(0, 1000, n)
    y = np.sin(x / 7.0)
    fig = Figure()
    fig.line(x, y)
    fig.build_payload()
    assert fig.decimate_view(100.0, 200.0, 800)[0]["traces"]
    fig.legend_toggle(0, True)
    assert fig.decimate_view(100.0, 200.0, 800)[0]["traces"] == []


def test_legend_toggle_validation_never_mutates() -> None:
    fig, _ = _density_fig()
    t = fig.traces[0]
    # Out-of-range category, non-bool hidden, and a non-categorical trace all
    # return None (malformed-client contract) and leave state untouched.
    assert (
        channel.handle_message(
            fig, {"type": "legend_toggle", "trace": 0, "category": 99, "hidden": True}
        )
        is None
    )
    assert (
        channel.handle_message(fig, {"type": "legend_toggle", "trace": 0, "hidden": "yes"}) is None
    )
    assert t.hidden_categories == set() and t.hidden is False

    plain = Figure()
    plain.scatter(np.arange(10.0), np.arange(10.0))
    with pytest.raises(ValueError):
        plain.legend_toggle(0, True, category=0)


def test_density_entry_ships_slim_categorical_spec() -> None:
    # A categorical density trace aggregates its per-point codes into the
    # mean-color plane, but the legend still needs the encoding to offer
    # category rows — without them the §10 density-tier category toggle is
    # unreachable. The spec ships slim: categories + palette, no `buf`.
    fig, _ = _density_fig()
    entry = fig.build_payload()[0]["traces"][0]
    assert entry["tier"] == "density"
    color = entry["color"]
    assert color["mode"] == "categorical"
    assert color["categories"] == ["A", "B", "C"]
    assert len(color["palette"]) == 3
    assert "buf" not in color

    # Continuous stays deliberately unshipped: a gradient legend row on an
    # aggregated surface would claim color == density.
    cont = Figure()
    rng = np.random.default_rng(3)
    xs = rng.normal(size=1000)
    cont.scatter(xs, rng.normal(size=1000), color=np.abs(xs), density=True)
    assert "color" not in cont.build_payload()[0]["traces"][0]


def test_legend_toggle_option() -> None:
    data = {"x": np.arange(8.0), "y": np.arange(8.0)}
    disabled = xy.scatter_chart(xy.scatter("x", "y", data=data), xy.legend(toggle=False))
    assert disabled.figure().legend_options["toggle"] is False
    default = xy.scatter_chart(xy.scatter("x", "y", data=data), xy.legend())
    assert "toggle" not in default.figure().legend_options
    with pytest.raises(ValueError):
        xy.legend(toggle="yes")


def test_legend_isolate_option() -> None:
    """`isolate` rides the wire the way `toggle`/`highlight` do: default on,
    only the opt-out is shipped, so existing specs stay byte-identical."""
    data = {"x": np.arange(8.0), "y": np.arange(8.0)}
    disabled = xy.scatter_chart(xy.scatter("x", "y", data=data), xy.legend(isolate=False))
    assert disabled.figure().legend_options["isolate"] is False
    default = xy.scatter_chart(xy.scatter("x", "y", data=data), xy.legend())
    assert "isolate" not in default.figure().legend_options
    # The knobs are independent: opting out of one leaves the others alone.
    only_toggle_off = xy.scatter_chart(
        xy.scatter("x", "y", data=data), xy.legend(toggle=False)
    ).figure()
    assert only_toggle_off.legend_options["toggle"] is False
    assert "isolate" not in only_toggle_off.legend_options
    with pytest.raises(ValueError):
        xy.legend(isolate="yes")
    # Public dataclass: the new field appends after the released order.
    assert xy.Legend(False, "upper right", 2, "Title", "c", {}, None, False, False).isolate is True


_TOGGLE_PROBE = """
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
    let rows = [];
    for (let i = 0; i < 200; i++) {
      rows = [...document.querySelectorAll('[data-xy-slot="legend_item"]')];
      if (rows.length >= 3) break;
      await sleep(25);
    }
    if (rows.length < 3) throw new Error(`expected 3 legend rows, got ${rows.length}`);
    const byName = (name) => rows.find((row) => row.textContent === name);
    const click = (row) => row.dispatchEvent(new MouseEvent("click"));
    const cat = view.gpuTraces[1];
    const fullN = cat.n;
    const a11yTotal = () => view._a11yPointGroups()
      .reduce((sum, g) => sum + view._a11yGroupCount(g), 0);
    const a11yBefore = a11yTotal();

    // Category toggle: filtered buffers, pick map, kernel notified.
    click(byName("A"));
    const afterHideN = cat.n;
    const hasVisMap = !!cat._visMap;
    let mappedClean = true;
    for (let j = 0; j < cat.n; j++) {
      if (cat._cpu.color[cat._visMap[j]] === 0) mappedClean = false;
    }
    const rowOff = byName("A").dataset.xyLegendOff !== undefined;
    const a11yAfterCategoryHide = a11yTotal();
    const categoryA11yCount = view._a11yGroupCount(cat);
    // The first trace owns flat rows 0..7. Advancing once from its last row
    // must reach the hidden category-A row 0 of the categorical trace, while
    // funnel stageNav keeps its separate visible-stage rule.
    const savedComm = view.comm;
    view.comm = null;
    view._a11yPointIndex = fullN - 1;
    view.canvas.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowRight", bubbles: true }));
    const hiddenCategoryReachable = view._hoverTarget?.g === cat
      && view._hoverTarget.index === 0
      && view._a11yKeyboardReadout?.total === a11yBefore;
    view.comm = savedComm;

    // Hovering a toggled-off row must not emphasize anything.
    byName("A").dispatchEvent(new PointerEvent("pointerenter"));
    const offHoverDims = view.gpuTraces.map((g) => g._legendDim ?? null);
    byName("A").dispatchEvent(new PointerEvent("pointerleave"));

    // Untoggle restores the full buffers.
    click(byName("A"));
    const restoredN = cat.n;
    const visMapCleared = !cat._visMap;

    // Whole-trace toggle: draw+pick skip flag and kernel notification.
    click(byName("alpha"));
    const alphaHidden = !!view.gpuTraces[0]._legendHidden;
    view._renderPick();
    const alphaUnpickable = view.gpuTraces[0].pickCount === 0;
    const a11yAfterTraceHide = a11yTotal();
    view.comm = null;
    view._a11yPointIndex = -1;
    view.canvas.dispatchEvent(new KeyboardEvent("keydown", { key: "Home", bubbles: true }));
    const hiddenTraceReachable = view._hoverTarget?.g === view.gpuTraces[0]
      && view._hoverTarget.index === 0
      && view._a11yKeyboardReadout?.total === a11yBefore;
    view.comm = savedComm;
    click(byName("alpha"));
    const alphaRestored = !view.gpuTraces[0]._legendHidden;

    document.body.setAttribute(
      "data-xy-legend-toggle",
      JSON.stringify({
        fullN, afterHideN, hasVisMap, mappedClean, rowOff, offHoverDims,
        restoredN, visMapCleared, alphaHidden, alphaUnpickable, alphaRestored,
        a11yBefore, a11yAfterCategoryHide, categoryA11yCount,
        hiddenCategoryReachable, a11yAfterTraceHide, hiddenTraceReachable,
        sent,
      })
    );
  } catch (err) {
    document.body.setAttribute(
      "data-xy-legend-toggle-error",
      String((err && err.stack) || err)
    );
  }
})();
</script>
"""


_DENSITY_TOGGLE_PROBE = """
<script>
(async () => {
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const b64 = (s) => Uint8Array.from(atob(s), (c) => c.charCodeAt(0)).buffer;
  try {
    const view = window.__fcProbeView;
    if (!view) throw new Error("no probe view captured");
    view._drawNow();
    view._raf = null;
    const sent = [];
    view.comm = { send: (m) => sent.push(m) };
    let rows = [];
    for (let i = 0; i < 200; i++) {
      rows = [...document.querySelectorAll('[data-xy-slot="legend_item"]')];
      if (rows.length >= 3) break;
      await sleep(25);
    }
    if (rows.length < 3) throw new Error(`expected 3 category rows, got ${rows.length}`);
    const byName = (name) => rows.find((row) => row.textContent === name);
    const click = (row) => row.dispatchEvent(new MouseEvent("click"));
    const g = view.gpuTraces[0];
    const gridTotal = () => {
      const d = g.density;
      let s = 0;
      for (let i = 0; i < d.grid.length; i++) s += d.grid[i];
      return Math.round(s);
    };
    const totalBefore = gridTotal();

    // Toggle category B off: the kernel must be notified AND a masked
    // re-bin must be REQUESTED even though the standing home aggregate
    // still covers the view (§10: filter-dirty beats aggregate-stands and
    // the T13 duplicate memo).
    click(byName("B"));
    await sleep(50);
    const maskReq = sent.find((m) => m.type === "density_view");

    // Feed the client the kernel's actual masked reply (precomputed by the
    // Python kernel below, byte-faithful envelope). It must REPLACE the
    // standing unfiltered texture, not land facts-only (§34: a covering
    // texture binned under another hidden set is a stale aggregate).
    const reply = window.__fcMaskedReply;
    reply.message.seq = maskReq ? maskReq.seq : -1;
    view._onKernelMsg(reply.message, reply.buffers.map(b64));
    const totalMasked = gridTotal();
    const keyMasked = g.density._filterKey;

    // Untoggle: same window, same screen — but a different hidden set, so
    // the "answered duplicate" memo must not swallow the restore request.
    click(byName("B"));
    await sleep(50);
    const restoreReq = sent.filter((m) => m.type === "density_view").length;
    const toggleMsgs = sent.filter((m) => m.type === "legend_toggle");

    document.body.setAttribute(
      "data-xy-density-toggle",
      JSON.stringify({
        totalBefore, toggleMsgs, maskReqSent: !!maskReq,
        totalMasked, keyMasked, densityViewCount: restoreReq,
      })
    );
  } catch (err) {
    document.body.setAttribute(
      "data-xy-density-toggle-error",
      String((err && err.stack) || err)
    );
  }
})();
</script>
"""


def test_browser_density_category_toggle_rebins() -> None:
    """The §10 density-tier category toggle, end to end against the real
    client: category rows exist (slim color spec), a toggle forces a masked
    re-bin request past every T13 elision layer (aggregate-stands, the
    answered-duplicate memo), the kernel's stamped reply repaints the
    standing texture (never facts-only across filter keys), and the
    untoggle re-requests. Each assertion is one of the elisions that
    silently swallowed the round-trip."""
    chromium = find_chromium()
    if not chromium:
        pytest.skip("no chromium available for the density toggle probe")

    chart, cat, x, y = density_category_chart()

    # The kernel's own masked reply for the home window — the byte-faithful
    # envelope a live transport would deliver after the toggle's
    # legend_toggle message.
    fig = chart.figure()
    fig.build_payload()
    assert (
        channel.handle_message(
            fig, {"type": "legend_toggle", "trace": 0, "category": 1, "hidden": True}
        )
        is None
    )
    reply = channel.handle_message(
        fig,
        {
            "type": "density_view",
            "trace": 0,
            "seq": 0,
            "x0": float(x.min()),
            "x1": float(x.max()),
            "y0": float(y.min()),
            "y1": float(y.max()),
            "w": 512,
            "h": 384,
        },
    )
    assert reply is not None
    masked_message, masked_buffers = reply
    entry = masked_message["traces"][0]
    assert entry["binning"].endswith("-masked") and entry["filter"] == {"hidden_categories": [1]}

    reply_js = json.dumps(
        {
            "message": masked_message,
            "buffers": [base64.b64encode(bytes(b)).decode() for b in masked_buffers],
        }
    )

    document = probe_document(
        chart,
        _DENSITY_TOGGLE_PROBE,
        head=f"<script>window.__fcMaskedReply = {reply_js};</script>",
    )

    with tempfile.TemporaryDirectory() as td:
        page = Path(td) / "density_toggle.html"
        payload = run_browser_probe(
            chromium, document, page, "data-xy-density-toggle", label="density toggle"
        )

    # Home grid bins every point.
    assert payload["totalBefore"] == pytest.approx(cat.size, rel=0.01), payload
    # The toggle synced the kernel...
    assert [(m["trace"], m["category"], m["hidden"]) for m in payload["toggleMsgs"]] == [
        (0, 1, True),
        (0, 1, False),
    ], payload
    # ...and REQUESTED the masked re-bin (aggregate-stands + dup-memo bypass).
    assert payload["maskReqSent"] is True, payload
    # The stamped reply repainted the standing texture: ~2/3 of the points.
    assert payload["totalMasked"] == pytest.approx((cat != 1).sum(), rel=0.02), payload
    assert payload["keyMasked"] == "1", payload
    # The untoggle re-requested despite the answered same-window memo.
    assert payload["densityViewCount"] == 2, payload


_DRILL_DIRTY_PROBE = """
<script>
(async () => {
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const b64 = (s) => Uint8Array.from(atob(s), (c) => c.charCodeAt(0)).buffer;
  try {
    const view = window.__fcProbeView;
    if (!view) throw new Error("no probe view captured");
    view._drawNow();
    view._raf = null;
    const sent = [];
    view.comm = { send: (m) => sent.push(m) };
    let rows = [];
    for (let i = 0; i < 200; i++) {
      rows = [...document.querySelectorAll('[data-xy-slot="legend_item"]')];
      if (rows.length >= 3) break;
      await sleep(25);
    }
    if (rows.length < 3) throw new Error(`expected 3 category rows, got ${rows.length}`);
    const byName = (name) => rows.find((row) => row.textContent === name);
    const g = view.gpuTraces[0];

    byName("B").dispatchEvent(new MouseEvent("click"));
    await sleep(50);
    const maskReq = sent.find((m) => m.type === "density_view");
    const dirtyAfterToggle = !!g._filterDirty;

    // Feed the kernel's masked POINTS reply (a window under the drill
    // budget). Its filter stamp matches the client's mask, so it is
    // admitted — but it lands no aggregate under that mask: the only
    // standing grid is still the unmasked home texture.
    const reply = window.__fcMaskedDrillReply;
    reply.message.seq = maskReq ? maskReq.seq : -1;
    view._onKernelMsg(reply.message, reply.buffers.map(b64));
    const drillApplied = !!g.drill;
    const dirtyAfterDrill = !!g._filterDirty;

    // The elision the flag exists to defeat (§10): with the unmasked home
    // aggregate still standing (and filter-blind), request planning must
    // keep forcing the full-window masked re-bin until a mask-stamped
    // AGGREGATE lands — otherwise the stale texture draws forever once the
    // drill retires.
    const plan = view._densityRequestPlan(g, view.view);
    const planForcesFullWindow = !!(plan && plan.step === false);

    document.body.setAttribute(
      "data-xy-drill-dirty",
      JSON.stringify({ maskReqSent: !!maskReq, dirtyAfterToggle, drillApplied,
                       dirtyAfterDrill, planForcesFullWindow })
    );
  } catch (err) {
    document.body.setAttribute(
      "data-xy-drill-dirty-error",
      String((err && err.stack) || err)
    );
  }
})();
</script>
"""


def test_browser_masked_drill_reply_keeps_filter_dirty() -> None:
    """A masked points-mode reply must NOT clear `_filterDirty`: it lands no
    aggregate under the mask, so the unmasked home texture is still the only
    standing grid. If the flag clears, `lodAggregateStands` (filter-blind)
    re-arms the T13 elision and the stale unmasked surface draws indefinitely
    once the drill retires, while the legend row reads hidden."""
    chromium = find_chromium()
    if not chromium:
        pytest.skip("no chromium available for the drill filter-dirty probe")

    chart, cat, x, y = density_category_chart()

    fig = chart.figure()
    fig.build_payload()
    channel.handle_message(
        fig, {"type": "legend_toggle", "trace": 0, "category": 1, "hidden": True}
    )
    reply = channel.handle_message(
        fig,
        {
            "type": "density_view",
            "trace": 0,
            "seq": 0,
            "x0": -0.02,
            "x1": 0.02,
            "y0": -0.02,
            "y1": 0.02,
            "w": 512,
            "h": 384,
        },
    )
    assert reply is not None
    drill_message, drill_buffers = reply
    entry = drill_message["traces"][0]
    assert entry["mode"] == "points"
    assert entry["filter"] == {"hidden_categories": [1]}

    reply_js = json.dumps(
        {
            "message": drill_message,
            "buffers": [base64.b64encode(bytes(b)).decode() for b in drill_buffers],
        }
    )

    document = probe_document(
        chart,
        _DRILL_DIRTY_PROBE,
        head=f"<script>window.__fcMaskedDrillReply = {reply_js};</script>",
    )

    with tempfile.TemporaryDirectory() as td:
        page = Path(td) / "drill_dirty.html"
        payload = run_browser_probe(
            chromium, document, page, "data-xy-drill-dirty", label="drill filter-dirty"
        )

    assert payload["maskReqSent"] is True, payload
    assert payload["dirtyAfterToggle"] is True, payload
    assert payload["drillApplied"] is True, payload
    # The contract under test: only a mask-stamped aggregate clears the flag.
    assert payload["dirtyAfterDrill"] is True, payload
    assert payload["planForcesFullWindow"] is True, payload


def test_browser_legend_click_toggles_series() -> None:
    chromium = find_chromium()
    if not chromium:
        pytest.skip("no chromium available for the legend toggle probe")

    codes = np.array(["A", "A", "A", "A", "A", "B", "B", "B"])
    data = {"x": np.arange(8.0), "y": np.arange(8.0)}
    chart = xy.scatter_chart(
        xy.scatter("x", "y", data=data, name="alpha"),
        xy.scatter("x", "y", data=data, color=codes),
        xy.legend(),
        width=520,
        height=340,
    )

    document = probe_document(chart, _TOGGLE_PROBE)

    with tempfile.TemporaryDirectory() as td:
        page = Path(td) / "legend_toggle.html"
        payload = run_browser_probe(
            chromium, document, page, "data-xy-legend-toggle", label="legend toggle"
        )

    assert payload["fullN"] == 8 and payload["afterHideN"] == 3, payload
    assert payload["hasVisMap"] is True and payload["mappedClean"] is True, payload
    assert payload["rowOff"] is True, payload
    # Off rows are inert for hover emphasis.
    assert payload["offHoverDims"] == [None, None], payload
    assert payload["restoredN"] == 8 and payload["visMapCleared"] is True, payload
    assert payload["alphaHidden"] is True and payload["alphaUnpickable"] is True, payload
    assert payload["alphaRestored"] is True, payload
    # Visual legend filtering must not silently remove ordinary point-series
    # data from the screen-reader walk or change its "Point N of total" count.
    assert payload["a11yBefore"] == 16, payload
    assert payload["a11yAfterCategoryHide"] == 16, payload
    assert payload["categoryA11yCount"] == 8, payload
    assert payload["hiddenCategoryReachable"] is True, payload
    assert payload["a11yAfterTraceHide"] == 16, payload
    assert payload["hiddenTraceReachable"] is True, payload
    # Kernel stays in sync: every click shipped a legend_toggle message.
    kinds = [
        (m.get("type"), m.get("trace"), m.get("category"), m.get("hidden")) for m in payload["sent"]
    ]
    assert kinds == [
        ("legend_toggle", 1, 0, True),
        ("legend_toggle", 1, 0, False),
        ("legend_toggle", 0, None, True),
        ("legend_toggle", 0, None, False),
    ], payload["sent"]


# Drives a real double-click the way a browser delivers it: click (detail 1),
# click (detail 2), dblclick — so the toggle handler's second-click guard and
# the isolate decision against the pre-gesture state are both exercised.
_ISOLATE_PROBE = """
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
    const toggles = [];
    const isolates = [];
    document.addEventListener("xy:legendtoggle", (e) => toggles.push(e.detail));
    document.addEventListener("xy:legendisolate", (e) => isolates.push(e.detail));
    let rows = [];
    for (let i = 0; i < 200; i++) {
      rows = [...document.querySelectorAll('[data-xy-slot="legend_item"]')];
      if (rows.length >= 3) break;
      await sleep(25);
    }
    if (rows.length < 3) throw new Error(`expected 3 legend rows, got ${rows.length}`);
    const byName = (name) => rows.find((row) => row.textContent === name);
    const click = (row, detail) => row.dispatchEvent(new MouseEvent("click", { detail }));
    const dbl = (row) => {
      click(row, 1);
      click(row, 2);
      row.dispatchEvent(new MouseEvent("dblclick", { detail: 2 }));
    };
    const cat = view.gpuTraces[1];
    const state = () => ({
      alphaHidden: !!view.gpuTraces[0]._legendHidden,
      offRows: ["alpha", "A", "B"].filter((n) => byName(n).dataset.xyLegendOff !== undefined),
      catN: cat.n,
      sentCount: sent.length,
      toggleEvents: toggles.length,
      isolateEvents: isolates.length,
    });
    const steps = { start: state() };

    dbl(byName("A"));
    steps.isolateA = state();
    dbl(byName("A"));
    steps.restore = state();
    // Isolate from a partly-hidden chart: hide alpha first, then isolate B.
    click(byName("alpha"), 1);
    steps.alphaOff = state();
    dbl(byName("B"));
    steps.isolateB = state();
    dbl(byName("B"));
    steps.restore2 = state();
    // Everything hidden, then double-click a hidden row: with toggle on the
    // first press already shows it alone, so the isolate pass has nothing to
    // change — the gesture is still an isolate and must say so.
    for (const name of ["alpha", "A", "B"]) {
      if (byName(name).dataset.xyLegendOff === undefined) click(byName(name), 1);
    }
    steps.allOff = state();
    dbl(byName("A"));
    steps.isolateFromAllHidden = state();
    // Keyboard: rows are focusable buttons. Enter toggles, Shift+Enter
    // isolates with no preceding toggle, and aria-pressed tracks shown.
    const key = (row, k, shift) =>
      row.dispatchEvent(new KeyboardEvent("keydown", { key: k, shiftKey: !!shift, cancelable: true }));
    steps.keyA11y = {
      tabIndex: byName("A").tabIndex,
      role: byName("A").getAttribute("role"),
      pressedA: byName("A").getAttribute("aria-pressed"),
      pressedB: byName("B").getAttribute("aria-pressed"),
    };
    key(byName("alpha"), "Enter");
    steps.keyToggle = state();
    key(byName("B"), " ", true);
    steps.keyIsolate = state();
    key(byName("B"), "Enter", true);
    steps.keyRestore = state();

    document.body.setAttribute(
      "data-xy-legend-isolate",
      JSON.stringify({ steps, sent, toggles, isolates })
    );
  } catch (err) {
    document.body.setAttribute(
      "data-xy-legend-isolate-error",
      String((err && err.stack) || err)
    );
  }
})();
</script>
"""


def _isolate_chart(**legend_kwargs):
    codes = np.array(["A", "A", "A", "A", "A", "B", "B", "B"])
    data = {"x": np.arange(8.0), "y": np.arange(8.0)}
    return xy.scatter_chart(
        xy.scatter("x", "y", data=data, name="alpha"),
        xy.scatter("x", "y", data=data, color=codes),
        xy.legend(**legend_kwargs),
        width=520,
        height=340,
    )


def _run_isolate_probe(chart, label: str) -> dict:
    chromium = find_chromium()
    if not chromium:
        pytest.skip("no chromium available for the legend isolate probe")
    document = probe_document(chart, _ISOLATE_PROBE)
    with tempfile.TemporaryDirectory() as td:
        page = Path(td) / "legend_isolate.html"
        return run_browser_probe(chromium, document, page, "data-xy-legend-isolate", label=label)


def _kinds(sent: list[dict]) -> list[tuple]:
    return [(m.get("trace"), m.get("category"), m.get("hidden")) for m in sent]


def test_browser_legend_double_click_isolates_series() -> None:
    payload = _run_isolate_probe(_isolate_chart(), "legend isolate")
    steps = payload["steps"]
    assert steps["start"]["offRows"] == [] and steps["start"]["catN"] == 8, steps

    # Double-click A: only category A stays — alpha and B hide, A's buffers
    # hold its five rows. The burst's first click had hidden A; the isolate
    # brought it back, so A itself is one of the changed rows.
    s = steps["isolateA"]
    assert s["alphaHidden"] is True and s["offRows"] == ["alpha", "B"], s
    assert s["catN"] == 5, s
    assert s["isolateEvents"] == 1, s
    # Double-click A again while it is the only one showing: everything back.
    s = steps["restore"]
    assert s["alphaHidden"] is False and s["offRows"] == [] and s["catN"] == 8, s
    assert s["isolateEvents"] == 2, s

    # A partly-hidden chart isolates the same way, and restores alpha too.
    assert steps["alphaOff"]["offRows"] == ["alpha"], steps["alphaOff"]
    s = steps["isolateB"]
    assert s["alphaHidden"] is True and s["offRows"] == ["alpha", "A"] and s["catN"] == 3, s
    s = steps["restore2"]
    assert s["alphaHidden"] is False and s["offRows"] == [] and s["catN"] == 8, s
    assert s["isolateEvents"] == 4, s

    # Kernel sync, message by message. Trace 0 = alpha; trace 1 categories
    # 0 = A, 1 = B. The second click of each burst ships nothing.
    assert _kinds(payload["sent"]) == [
        (1, 0, True),  # dbl(A): first click toggles A off
        (0, None, True),  # isolate, legend order: alpha off, A back on, B off
        (1, 0, False),
        (1, 1, True),
        (1, 0, True),  # dbl(A) again: first click toggles A off
        (0, None, False),  # restore all, legend order
        (1, 0, False),
        (1, 1, False),
        (0, None, True),  # click(alpha)
        (1, 1, True),  # dbl(B): first click toggles B off
        (1, 0, True),  # isolate B: A off, B back on (alpha already off)
        (1, 1, False),
        (1, 1, True),  # dbl(B) again: first click toggles B off
        (0, None, False),  # restore all
        (1, 0, False),
        (1, 1, False),
        (0, None, True),  # hide everything, one click each
        (1, 0, True),
        (1, 1, True),
        (1, 0, False),  # dbl(A) from all-hidden: the first click shows A alone;
        # (the isolate pass has nothing left to change)
        (0, None, False),  # Enter on alpha: shown
        (0, None, True),  # Shift+Space on B: alpha off, A off, B on
        (1, 0, True),
        (1, 1, False),
        (0, None, False),  # Shift+Enter on lone B: restore all
        (1, 0, False),
    ], payload["sent"]
    # From all-hidden, the gesture ends with A isolated and says so, even
    # though the isolate pass itself changed no row.
    assert steps["allOff"]["offRows"] == ["alpha", "A", "B"], steps["allOff"]
    s = steps["isolateFromAllHidden"]
    assert s["alphaHidden"] is True and s["offRows"] == ["alpha", "B"] and s["catN"] == 5, s
    assert s["isolateEvents"] == 5, s
    # One xy:legendtoggle per changed row (matches the wire), one
    # xy:legendisolate per gesture naming the row and the direction.
    assert len(payload["toggles"]) == len(payload["sent"]), payload["toggles"]
    assert [(e["name"], e["isolated"], e.get("category")) for e in payload["isolates"]] == [
        ("A", True, 0),
        ("A", False, 0),
        ("B", True, 1),
        ("B", False, 1),
        ("A", True, 0),
        ("B", True, 1),  # Shift+Space on B, from "A alone": no first-click toggle
        ("B", False, 1),  # Shift+Enter on B while it is the only one showing
    ], payload["isolates"]
    # Keyboard access: focusable button rows, aria-pressed = shown.
    assert steps["keyA11y"] == {
        "tabIndex": 0,
        "role": "button",
        "pressedA": "true",
        "pressedB": "false",
    }, steps["keyA11y"]
    s = steps["keyToggle"]  # Enter on hidden alpha shows it: alpha + A showing
    assert s["alphaHidden"] is False and s["offRows"] == ["B"], s
    s = steps["keyIsolate"]  # Shift+Space on hidden B isolates it directly
    assert s["alphaHidden"] is True and s["offRows"] == ["alpha", "A"] and s["catN"] == 3, s
    s = steps["keyRestore"]  # Shift+Enter on the lone row restores everything
    assert s["alphaHidden"] is False and s["offRows"] == [] and s["catN"] == 8, s
    assert payload["isolates"][0]["traces"] == [1], payload["isolates"][0]


def test_browser_legend_isolate_opt_out_keeps_plain_toggles() -> None:
    """`isolate=False`: two rapid clicks are two toggles (net no change) and
    the dblclick itself does nothing — the pre-#505 behavior, byte for byte
    on the wire."""
    payload = _run_isolate_probe(_isolate_chart(isolate=False), "legend isolate off")
    steps = payload["steps"]
    s = steps["isolateA"]
    assert s["alphaHidden"] is False and s["offRows"] == [] and s["catN"] == 8, s
    assert s["isolateEvents"] == 0, s
    assert _kinds(payload["sent"])[:2] == [(1, 0, True), (1, 0, False)], payload["sent"]
    assert steps["restore2"]["isolateEvents"] == 0, steps["restore2"]
    assert steps["restore2"]["offRows"] == ["alpha"], steps["restore2"]  # the lone single click
    # With isolation off the all-hidden double-click was two plain toggles,
    # so every row is hidden going in. Keyboard: Enter still toggles (alpha
    # back on); Shift+Space and Shift+Enter are inert — no isolate, no change.
    assert steps["allOff"]["offRows"] == ["alpha", "A", "B"], steps["allOff"]
    assert steps["keyToggle"]["offRows"] == ["A", "B"], steps["keyToggle"]
    assert steps["keyIsolate"]["offRows"] == ["A", "B"], steps["keyIsolate"]
    assert steps["keyRestore"]["offRows"] == ["A", "B"], steps["keyRestore"]
    assert steps["keyRestore"]["isolateEvents"] == 0, steps["keyRestore"]
    assert steps["keyRestore"]["sentCount"] == steps["keyToggle"]["sentCount"], steps["keyRestore"]


def test_browser_legend_isolate_without_toggle() -> None:
    """`toggle=False` leaves single clicks inert but double-click still
    isolates, deciding against the (unchanged) current state."""
    payload = _run_isolate_probe(_isolate_chart(toggle=False), "legend isolate no toggle")
    steps = payload["steps"]
    s = steps["isolateA"]
    assert s["alphaHidden"] is True and s["offRows"] == ["alpha", "B"] and s["catN"] == 5, s
    s = steps["restore"]
    assert s["offRows"] == [] and s["catN"] == 8 and s["isolateEvents"] == 2, s
    # The single click on alpha was inert, so isolate B hides alpha itself.
    assert steps["alphaOff"]["offRows"] == [], steps["alphaOff"]
    assert _kinds(payload["sent"]) == [
        (0, None, True),
        (1, 1, True),
        (0, None, False),
        (1, 1, False),
        (0, None, True),
        (1, 0, True),
        (0, None, False),
        (1, 0, False),
        # The three hide-clicks are inert, so the last double-click isolates A
        # from an all-showing chart: alpha and B hide, A was never toggled.
        (0, None, True),
        (1, 1, True),
        # Enter on alpha is inert with toggle off; Shift+Space on hidden B
        # isolates B (A off, B on; alpha already off); Shift+Enter restores.
        (1, 0, True),
        (1, 1, False),
        (0, None, False),
        (1, 0, False),
    ], payload["sent"]
    assert steps["allOff"]["offRows"] == [], steps["allOff"]
    s = steps["isolateFromAllHidden"]
    assert s["offRows"] == ["alpha", "B"] and s["catN"] == 5 and s["isolateEvents"] == 5, s
    assert steps["keyToggle"]["offRows"] == ["alpha", "B"], steps["keyToggle"]
    assert steps["keyIsolate"]["offRows"] == ["alpha", "A"], steps["keyIsolate"]
    assert steps["keyRestore"]["offRows"] == [] and steps["keyRestore"]["isolateEvents"] == 7, (
        steps["keyRestore"]
    )


# --- the visible-row cache is bounded, and it is reported (§27) --------------


def test_legend_vis_cache_is_dropped_when_nothing_is_hidden() -> None:
    """Un-hiding everything releases the index, instead of pinning 8 B/row.

    The cache exists so a pan/zoom sequence does not repeat the O(N) code scan
    while the predicate holds. Once no category is hidden there is no consumer
    for it at all, so keeping it is pure retention — and it was never dropped,
    never invalidated and never reported.
    """
    from xy import interaction

    fig, _ = _density_fig(200_000)
    trace = fig.traces[0]
    assert trace._legend_vis_cache is None

    channel.handle_message(
        fig, {"type": "legend_toggle", "trace": 0, "category": 1, "hidden": True}
    )
    interaction.density_view(fig, trace.id, -4.0, 4.0, -4.0, 4.0, 256, 192)
    cached = trace._legend_vis_cache
    assert cached is not None and cached[1].size > 0
    # ...and it shows up in the report while it is held.
    assert fig.memory_report()["legend_vis_cache_bytes"] == cached[1].nbytes

    # The un-hide itself releases it. Waiting for the next `density_view` to
    # notice would pin the index whenever that view never comes — and a legend
    # click restoring every series is a perfectly ordinary last interaction.
    channel.handle_message(
        fig, {"type": "legend_toggle", "trace": 0, "category": 1, "hidden": False}
    )
    assert trace._legend_vis_cache is None
    assert fig.memory_report()["legend_vis_cache_bytes"] == 0

    # ...and a view afterwards neither resurrects nor re-pins it.
    interaction.density_view(fig, trace.id, -4.0, 4.0, -4.0, 4.0, 256, 192)
    assert trace._legend_vis_cache is None
    assert fig.memory_report()["legend_vis_cache_bytes"] == 0


def test_legend_vis_cache_survives_a_partial_unhide() -> None:
    """Only an empty hidden set releases it; with one category still hidden the
    cache is still live and must be re-keyed, not dropped."""
    from xy import interaction

    fig, _ = _density_fig(200_000)
    trace = fig.traces[0]
    for code in (0, 1):
        channel.handle_message(
            fig, {"type": "legend_toggle", "trace": 0, "category": code, "hidden": True}
        )
    interaction.density_view(fig, trace.id, -4.0, 4.0, -4.0, 4.0, 256, 192)
    two_hidden = trace._legend_vis_cache
    assert two_hidden is not None

    channel.handle_message(
        fig, {"type": "legend_toggle", "trace": 0, "category": 0, "hidden": False}
    )
    assert trace._legend_vis_cache is not None  # still one category hidden
    interaction.density_view(fig, trace.id, -4.0, 4.0, -4.0, 4.0, 256, 192)
    one_hidden = trace._legend_vis_cache
    assert one_hidden is not None
    assert one_hidden[0] != two_hidden[0]  # re-keyed on the new hidden set
    assert one_hidden[1].size > two_hidden[1].size  # and more rows are visible

    channel.handle_message(
        fig, {"type": "legend_toggle", "trace": 0, "category": 1, "hidden": False}
    )
    assert trace._legend_vis_cache is None
    assert fig.memory_report()["legend_vis_cache_bytes"] == 0


def test_whole_trace_hide_leaves_the_category_cache_alone() -> None:
    """`hidden=True` with no category is the trace-level switch; it shares
    nothing with the per-category predicate and must not drop its cache."""
    from xy import interaction

    fig, _ = _density_fig(200_000)
    trace = fig.traces[0]
    channel.handle_message(
        fig, {"type": "legend_toggle", "trace": 0, "category": 1, "hidden": True}
    )
    interaction.density_view(fig, trace.id, -4.0, 4.0, -4.0, 4.0, 256, 192)
    assert trace._legend_vis_cache is not None

    channel.handle_message(fig, {"type": "legend_toggle", "trace": 0, "hidden": False})
    assert trace.hidden_categories == {1}
    assert trace._legend_vis_cache is not None


def test_legend_vis_cache_bytes_is_counted_in_resident_total() -> None:
    """§27: if a number isn't in the report, it isn't real."""
    from xy import interaction

    fig, _ = _density_fig(200_000)
    channel.handle_message(
        fig, {"type": "legend_toggle", "trace": 0, "category": 1, "hidden": True}
    )
    interaction.density_view(fig, fig.traces[0].id, -4.0, 4.0, -4.0, 4.0, 256, 192)
    report = fig.memory_report()
    assert report["legend_vis_cache_bytes"] > 0
    assert report["resident_array_bytes"] >= (
        report["canonical_capacity_bytes"]
        + report["channel_bytes"]
        + report["pyramid_bytes"]
        + report["bin_color_bytes"]
        + report["legend_vis_cache_bytes"]
    )


_BEST_HOLD_PROBE = """
<script>
(async () => {
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  try {
    const view = window.__fcProbeView;
    if (!view) throw new Error("no probe view captured");
    view._drawNow();
    for (let i = 0; i < 200 && !view.gpuTraces[0]._cpu; i++) await sleep(25);
    await sleep(400);
    const lg = view.root.querySelector('[data-xy-slot="legend"]');
    const rows = [...view.root.querySelectorAll('[data-xy-slot="legend_item"]')];
    const alpha = rows.find((r) => r.textContent === "Alpha");
    const where = () => [lg.dataset.xyLegendLoc, Math.round(lg.getBoundingClientRect().top)];
    const click = (detail) => alpha.dispatchEvent(new MouseEvent("click", { bubbles: true, detail }));
    const start = where();
    // Hide Alpha and let the scorer settle: the upper corners are free now.
    click(1); await sleep(900); const hidden = where();
    // A real double-click: first press shows Alpha again under the legend,
    // second press arrives 350 ms later (inside any OS double-click window).
    click(1); await sleep(350); const betweenPresses = where();
    click(2); alpha.dispatchEvent(new MouseEvent("dblclick", { bubbles: true, detail: 2 }));
    const afterSecondPress = where();
    // Past the hold, scoring resumes against the isolated state.
    await sleep(1000); const settled = where();
    document.body.setAttribute("data-xy-legend-best-hold", JSON.stringify({
      start, hidden, betweenPresses, afterSecondPress, settled,
      off: rows.map((r) => [r.textContent, r.hasAttribute("data-xy-legend-off")]),
    }));
  } catch (err) {
    document.body.setAttribute("data-xy-legend-best-hold-error", String((err && err.stack) || err));
  }
})();
</script>
"""


def test_browser_best_legend_holds_still_through_a_double_click() -> None:
    """`loc="best"` re-scores after every toggle. The first press of a
    double-click on a hidden row shows it; when it lands under the legend the
    box moved before the second press (upper right -> lower right, 290 px, in
    350 ms), the press missed the row and the gesture degraded to a toggle.
    The box is now held for 700 ms after a legend click and re-scored once
    the burst is over."""
    chromium = find_chromium()
    if not chromium:
        pytest.skip("no chromium available for the legend hold probe")
    rng = np.random.default_rng(0)
    chart = xy.scatter_chart(
        # Alpha blankets the upper 70 %; Beta dusts the bottom. With both on,
        # the least-covered corner is a lower one; with Alpha off, an upper one.
        xy.scatter(rng.uniform(0.0, 1.0, 4000), rng.uniform(0.3, 1.0, 4000), name="Alpha", size=8),
        xy.scatter(rng.uniform(0.0, 1.0, 300), rng.uniform(0.0, 0.35, 300), name="Beta", size=4),
        xy.legend(loc="best"),
        width=640,
        height=400,
    )
    document = probe_document(chart, _BEST_HOLD_PROBE)
    with tempfile.TemporaryDirectory() as td:
        payload = run_browser_probe(
            chromium,
            document,
            Path(td) / "hold.html",
            "data-xy-legend-best-hold",
            label="best hold",
        )
    assert payload["start"][0].startswith("lower"), payload
    assert payload["hidden"][0].startswith("upper"), payload  # the scenario is live
    assert payload["betweenPresses"] == payload["hidden"], payload
    assert payload["afterSecondPress"] == payload["hidden"], payload
    # The gesture completed as an isolate, and relocation resumed afterwards.
    assert payload["off"] == [["Alpha", False], ["Beta", True]], payload
    assert payload["settled"][0].startswith("lower"), payload
