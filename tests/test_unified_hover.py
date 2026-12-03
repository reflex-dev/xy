"""Unified hover — Plotly's ``hovermode="x unified"`` (interaction spec §7.1).

Python half: the ``hover_mode`` switch validates, reaches the wire spec from
both the chart keyword and ``interaction_config``, and a ``silent`` pick
refines a unified row without firing ``on_hover`` again. Browser half drives
the real render client in headless Chromium: the cursor snaps to the nearest
x anywhere over the plot, every series reports its value there, the spike line
marks the snapped x, kernel exact-value replies refine each row, and closest
mode is unchanged.
"""

from __future__ import annotations

import dataclasses
import os
from pathlib import Path

import pytest

import xy
from conftest import run_browser_probe
from xy._figure import Figure
from xy.channel import ChannelCallbacks, handle_message
from xy.export import find_chromium

_RENDER_CALL = 'xy.renderStandalone(document.getElementById("chart"), spec, buf);'
_DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri"]


def _weekly(*children, mark=xy.line, chart=xy.line_chart, **kwargs) -> xy.Chart:
    return chart(
        mark(_DAYS, [5, 5, 5, 11, 0], name="Booked"),
        mark(_DAYS, [0, 2, 5, 5, 0], name="Held"),
        mark(_DAYS, [0, 1, 4, 3, 0], name="Qualified held"),
        *children,
        width=640,
        height=360,
        **kwargs,
    )


# -- Python surface -----------------------------------------------------------


@pytest.mark.parametrize("mode", ["closest", "x unified", "y unified"])
def test_hover_mode_reaches_the_wire_from_chart_and_config(mode: str) -> None:
    by_kwarg = _weekly(hover_mode=mode).figure()._interaction_spec()
    by_config = (
        xy.line_chart(xy.line([0, 1], [0, 1]), xy.interaction_config(hover_mode=mode))
        .figure()
        ._interaction_spec()
    )
    assert by_kwarg["hover_mode"] == mode
    assert by_config["hover_mode"] == mode


def _mode(chart: xy.Chart) -> str | None:
    return chart.figure()._interaction_spec().get("hover_mode")


@pytest.mark.parametrize("chart", [xy.line_chart, xy.area_chart])
def test_line_and_area_charts_default_to_x_unified(chart) -> None:
    mark = xy.area if chart is xy.area_chart else xy.line
    assert _mode(_weekly(mark=mark, chart=chart)) == "x unified"


@pytest.mark.parametrize("chart", [xy.scatter_chart, xy.bar_chart])
def test_other_charts_leave_hover_mode_unset(chart) -> None:
    mark = xy.bar if chart is xy.bar_chart else xy.scatter
    assert _mode(_weekly(mark=mark, chart=chart)) is None


def test_explicit_closest_overrides_the_line_default() -> None:
    assert _mode(_weekly(hover_mode="closest")) == "closest"
    assert _mode(_weekly(xy.interaction_config(hover_mode="closest"))) == "closest"


@pytest.mark.parametrize(
    "tooltip",
    [
        xy.tooltip(title="Day {x}"),
        xy.tooltip(fields=["y"]),
        xy.tooltip(render=lambda row: row),
    ],
    ids=["title", "fields", "render"],
)
def test_per_row_tooltips_keep_closest_on_line_charts(tooltip) -> None:
    # A one-row template is ignored by the unified readout, so the default
    # does not silently drop it; an explicit mode still wins.
    assert _mode(_weekly(tooltip)) is None
    assert _mode(_weekly(tooltip, hover_mode="x unified")) == "x unified"


def test_format_only_tooltip_keeps_the_unified_default() -> None:
    assert _mode(_weekly(xy.tooltip(format={"y": ".1f"}))) == "x unified"


@pytest.mark.parametrize("bad", ["x", "y", "unified", "X Unified", True, 1])
def test_hover_mode_rejects_unknown_modes(bad) -> None:
    with pytest.raises(ValueError, match="hover_mode must be one of"):
        Figure().set_interaction(hover_mode=bad)


def test_plain_axis_mode_names_the_unified_spelling() -> None:
    with pytest.raises(ValueError, match="'x unified'"):
        Figure().set_interaction(hover_mode="x")


def test_silent_pick_refines_without_firing_on_hover() -> None:
    fig = Figure().scatter([0.0, 1.0, 2.0], [3.0, 4.0, 5.0])
    fired: list[dict] = []
    callbacks = ChannelCallbacks(on_hover=fired.append)

    loud = handle_message(fig, {"type": "pick", "seq": 7, "trace": 0, "index": 1}, None, callbacks)
    quiet = handle_message(
        fig, {"type": "pick", "seq": 8, "trace": 0, "index": 2, "silent": True}, None, callbacks
    )

    assert loud is not None and quiet is not None
    assert loud[0]["seq"] == 7 and loud[0]["row"]["y"] == 4.0
    assert quiet[0]["seq"] == 8 and quiet[0]["row"]["y"] == 5.0
    assert [row["index"] for row in fired] == [1]


# -- browser ------------------------------------------------------------------


def _run(tmp_path: Path, document: str, attribute: str, label: str) -> dict:
    chromium = find_chromium()
    if chromium is None:
        # `run_browser_probe` enforces XY_REQUIRE_BROWSER, so a skip before
        # reaching it must honor the variable too.
        if os.environ.get("XY_REQUIRE_BROWSER"):
            pytest.fail(f"{label}: XY_REQUIRE_BROWSER is set but no chromium was found")
        pytest.skip("Chromium unavailable")
    return run_browser_probe(
        chromium, document, tmp_path / f"{attribute}.html", attribute, label=label
    )


_PROBE_PRELUDE = """
  const view = xy.renderStandalone(document.getElementById("chart"), spec, buf);
  try {
    view._drawNow();
    const c = view.canvas;
    const r = c.getBoundingClientRect();
    const move = (cssX, cssY) => c.dispatchEvent(new PointerEvent("pointermove", {
      clientX: r.left + cssX, clientY: r.top + cssY, bubbles: true, cancelable: true,
    }));
    // Canvas-relative pixel x of category `i` on the x axis.
    const pxOf = (i) => view._projectDataPoint("x", "y", i, 0)[0] - view.plot.x;
    const text = () => [...view.tooltip.children].map((row) => row.textContent);
    const shown = () => view.tooltip.style.display === "block";
    const spike = () => view.root.querySelector('[data-xy-slot="crosshair_x"]');
    const hovers = [];
    view.root.addEventListener("xy:hover", (e) => hovers.push(e.detail));
"""

_PROBE_CATCH = """
  } catch (err) {
    document.body.setAttribute("%s-error", String((err && err.stack) || err));
  }
"""

_UNIFIED_PROBE = (
    _PROBE_PRELUDE
    + """
    // Between Wed (2) and Thu (3), nearer Thu, well away from any line.
    const between = pxOf(2) + 0.7 * (pxOf(3) - pxOf(2));
    move(between, 4);
    const lines = text();
    const snappedHeading = lines[0] === "Thu";
    const everySeries = JSON.stringify(lines.slice(1))
      === JSON.stringify(["Booked11", "Held5", "Qualified held3"]);
    const swatches = [...view.tooltip.querySelectorAll('[data-xy-slot="tooltip_swatch"]')];
    const swatchesPainted = swatches.length === 3 && swatches.every(
      (s) => /^rgb\\(/.test(s.style.getPropertyValue("--xy-tooltip-swatch-paint")));
    const line = spike();
    const spikeAtThu = !!line && line.style.display === "block"
      && Math.abs(parseFloat(line.style.left) - (pxOf(3) + view.plot.x)) < 0.6;
    // The readout sits beside the spike, never over it.
    const tipLeft = parseFloat(view.tooltip.style.left);
    const tipRight = tipLeft + view.tooltip.offsetWidth;
    const besideSpike = tipLeft > parseFloat(line.style.left)
      || tipRight < parseFloat(line.style.left);

    const event = hovers[hovers.length - 1];
    const eventCarriesEveryPoint = !!event && event.points.length === 3
      && event.hover_mode === "x unified" && event.row.x === "Thu"
      && event.points.map((p) => p.trace).join("|") === "Booked|Held|Qualified held";

    // Moving vertically at the same x keeps the readout: no new hover event.
    const before = hovers.length;
    move(between, view.plot.h - 4);
    const stableAtSameX = hovers.length === before && text()[0] === "Thu" && shown();

    // Crossing the midpoint re-snaps to Wed.
    move(pxOf(2) + 0.3 * (pxOf(3) - pxOf(2)), 4);
    const resnapped = text()[0] === "Wed" && hovers.length === before + 1;

    // Leaving clears the readout and the spike (crosshair is off).
    c.dispatchEvent(new PointerEvent("pointerleave", { bubbles: true }));
    const cleared = !shown() && spike().style.display === "none" && view._unified === null;

    document.body.setAttribute("data-xy-unified-probe", JSON.stringify({
      snappedHeading, everySeries, swatchesPainted, spikeAtThu, besideSpike,
      eventCarriesEveryPoint, stableAtSameX, resnapped, cleared,
    }));
"""
    + _PROBE_CATCH % "data-xy-unified-probe"
)


def test_x_unified_snaps_to_nearest_x_and_lists_every_series(tmp_path: Path) -> None:
    html = _weekly(hover_mode="x unified", hover=True).to_html()
    assert _RENDER_CALL in html
    result = _run(
        tmp_path,
        html.replace(_RENDER_CALL, _UNIFIED_PROBE),
        "data-xy-unified-probe",
        label="unified hover probe",
    )
    assert result == {key: True for key in result}, result


_KERNEL_PROBE = (
    _PROBE_PRELUDE
    + """
    const sent = [];
    view.comm = { send: (m) => sent.push(m) };
    move(pxOf(3), 4);
    const picks = sent.filter((m) => m.type === "pick");
    const onePickPerRow = picks.length === 3
      && picks.every((m, k) => m.seq === picks[0].seq + k)
      && picks.map((m) => m.trace).join(",") === "0,1,2";
    // Exactly one pick may fire Python's on_hover.
    const oneLoudPick = picks.filter((m) => m.silent !== true).length === 1;

    // The exact reply for "Held" refines that row only.
    const held = picks[1];
    view._onKernelMsg({ type: "pick_result", seq: held.seq,
      row: { trace: held.trace, index: held.index, x: 3, y: 5.25 } }, []);
    const refined = JSON.stringify(text())
      === JSON.stringify(["Thu", "Booked11", "Held5.25", "Qualified held3"]);
    // A null reply (a drill swap raced the pick) keeps the local value.
    view._onKernelMsg({ type: "pick_result", seq: picks[2].seq, row: null }, []);
    const nullKeepsRow = shown() && text()[3] === "Qualified held3";
    const exactBefore = hovers.filter((d) => d.exact).length;
    view._onKernelMsg({ type: "pick_result", seq: picks[0].seq,
      row: { trace: 0, index: 3, x: 3, y: 11 } }, []);
    // Once every row has answered, one exact event carries all of them.
    const exactEvents = hovers.filter((d) => d.exact);
    const exactOnceComplete = exactBefore === 0 && exactEvents.length === 1
      && exactEvents[0].points.length === 3
      && exactEvents[0].points[1].row.y === 5.25;

    // A late reply for an abandoned readout must not resurrect it.
    c.dispatchEvent(new PointerEvent("pointerleave", { bubbles: true }));
    view._onKernelMsg({ type: "pick_result", seq: held.seq,
      row: { trace: held.trace, index: held.index, x: 3, y: 5.25 } }, []);
    const staleIgnored = !shown();

    document.body.setAttribute("data-xy-unified-kernel-probe", JSON.stringify({
      onePickPerRow, oneLoudPick, refined, nullKeepsRow, exactOnceComplete, staleIgnored,
    }));
"""
    + _PROBE_CATCH % "data-xy-unified-kernel-probe"
)


def test_x_unified_refines_each_row_from_kernel_picks(tmp_path: Path) -> None:
    html = _weekly(hover_mode="x unified", hover=True).to_html()
    result = _run(
        tmp_path,
        html.replace(_RENDER_CALL, _KERNEL_PROBE),
        "data-xy-unified-kernel-probe",
        label="unified hover kernel probe",
    )
    assert result == {key: True for key in result}, result


_CLOSEST_PROBE = (
    _PROBE_PRELUDE
    + """
    move(pxOf(2) + 0.5 * (pxOf(3) - pxOf(2)), 4);
    const nothingBetweenPoints = !shown();
    const noSpike = spike() === null;
    document.body.setAttribute("data-xy-closest-probe", JSON.stringify({
      nothingBetweenPoints, noSpike,
    }));
"""
    + _PROBE_CATCH % "data-xy-closest-probe"
)


def test_closest_mode_is_unchanged(tmp_path: Path) -> None:
    result = _run(
        tmp_path,
        _weekly(hover_mode="closest").to_html().replace(_RENDER_CALL, _CLOSEST_PROBE),
        "data-xy-closest-probe",
        label="closest hover probe",
    )
    assert result == {key: True for key in result}, result


_DISTANCE_PROBE = (
    _PROBE_PRELUDE
    + """
    // "Dense" samples every 0.1; "Sparse" only at 0 and 10. At x=5 the sparse
    // series has no point within the hover distance, so it is left out.
    const xAt = (v) => view._projectDataPoint("x", "y", v, 0)[0] - view.plot.x;
    move(xAt(5.02), 4);
    const midOnlyDense = JSON.stringify(text().slice(1)) === JSON.stringify(["Dense5"]);
    move(xAt(10), 4);
    const endBoth = text().length === 3 && text()[0] === "10";
    // Binary search on the sorted column agrees with a full scan.
    const g = view.gpuTraces[0];
    let agree = true;
    for (let v = -1; v <= 11; v += 0.037) {
      const fast = view._unifiedNearestIndex(g, "x", v);
      let best = -1, bestDist = Infinity;
      for (let i = 0; i < g._cpu.x.length; i++) {
        const d = Math.abs(view._unifiedValue(g, "x", i) - v);
        if (d < bestDist) { bestDist = d; best = i; }
      }
      const tie = Math.abs(Math.abs(view._unifiedValue(g, "x", fast) - v) - bestDist) < 1e-9;
      if (fast !== best && !tie) agree = false;
    }
    const sortedCached = g._unifiedSortCache.x.sorted === true;
    document.body.setAttribute("data-xy-distance-probe", JSON.stringify({
      midOnlyDense, endBoth, agree, sortedCached,
    }));
"""
    + _PROBE_CATCH % "data-xy-distance-probe"
)


def test_series_beyond_the_hover_distance_are_left_out(tmp_path: Path) -> None:
    dense_x = [i / 10 for i in range(101)]
    chart = xy.line_chart(
        xy.line(dense_x, [round(v, 1) for v in dense_x], name="Dense"),
        xy.line([0.0, 10.0], [1.0, 2.0], name="Sparse"),
        width=640,
        height=360,
        hover_mode="x unified",
    )
    result = _run(
        tmp_path,
        chart.to_html().replace(_RENDER_CALL, _DISTANCE_PROBE),
        "data-xy-distance-probe",
        label="unified hover distance probe",
    )
    assert result == {key: True for key in result}, result


_Y_PROBE = (
    _PROBE_PRELUDE
    + """
    const yAt = (v) => view._projectDataPoint("x", "y", 0, v)[1] - view.plot.y;
    move(view.plot.w / 2, yAt(2.1));
    const heading = text()[0] === "2";
    const rows = JSON.stringify(text().slice(1)) === JSON.stringify(["A1", "B3"]);
    const line = view.root.querySelector('[data-xy-slot="crosshair_y"]');
    const horizontalSpike = !!line && line.style.display === "block"
      && Math.abs(parseFloat(line.style.top) - (yAt(2) + view.plot.y)) < 0.6
      && spike().style.display === "none";
    document.body.setAttribute("data-xy-y-probe", JSON.stringify({
      heading, rows, horizontalSpike,
    }));
"""
    + _PROBE_CATCH % "data-xy-y-probe"
)


def test_y_unified_is_the_transpose(tmp_path: Path) -> None:
    chart = xy.scatter_chart(
        xy.scatter([1.0, 5.0], [2.0, 8.0], name="A"),
        xy.scatter([3.0, 6.0], [2.0, 9.0], name="B"),
        width=640,
        height=360,
        hover_mode="y unified",
    )
    result = _run(
        tmp_path,
        chart.to_html().replace(_RENDER_CALL, _Y_PROBE),
        "data-xy-y-probe",
        label="y unified probe",
    )
    assert result == {key: True for key in result}, result


_POLAR_PROBE = (
    _PROBE_PRELUDE
    + """
    // Hover right on the r=2 point at theta=1: closest-point readout, no
    // unified heading, swatches, or spike.
    const [px, py] = view._projectDataPoint("x", "y", 1.0, 2.0);
    move(px - view.plot.x, py - view.plot.y);
    const closestReadout = shown() && view._unified == null
      && !view.tooltip.querySelector('[data-xy-slot="tooltip_swatch"]');
    const noSpike = spike() === null;
    const resolvedClosest = view._hoverMode() === "closest";
    document.body.setAttribute("data-xy-polar-probe", JSON.stringify({
      closestReadout, noSpike, resolvedClosest,
    }));
"""
    + _PROBE_CATCH % "data-xy-polar-probe"
)


def test_polar_keeps_closest_hover(tmp_path: Path) -> None:
    chart = xy.polar_chart(
        xy.scatter([0.0, 1.0, 2.0], [1.0, 2.0, 3.0], size=8),
        width=480,
        height=480,
        hover_mode="x unified",
    )
    # The setting rides the wire unchanged; the client resolves polar to closest.
    assert chart.figure()._interaction_spec()["hover_mode"] == "x unified"
    result = _run(
        tmp_path,
        chart.to_html().replace(_RENDER_CALL, _POLAR_PROBE),
        "data-xy-polar-probe",
        label="polar unified fallback probe",
    )
    assert result == {key: True for key in result}, result


def test_interaction_field_is_appended_for_positional_callers() -> None:
    names = [f.name for f in dataclasses.fields(xy.Interaction)]
    assert names[-1] == "hover_mode"
    assert names.index("crosshair") + 1 == names.index("navigation")


_FILTERED_PROBE = (
    _PROBE_PRELUDE
    + """
    // Hide category "B" (code 1): rows 1 and 2 drop out, rows 0 and 3 stay,
    // and the drawn count shrinks to 2 while shipped row 3 is still visible.
    const g = view.gpuTraces[0];
    view._filterScatterRows(g, new Set([1]));
    view._drawNow();
    const filtered = g.n === 2 && Array.from(g._visMap).join(",") === "0,3";
    const xAt = (v) => view._projectDataPoint("x", "y", v, 0)[0] - view.plot.x;
    move(xAt(2.9), 4);
    const snapsVisibleRow = text()[0] === "3";
    const hit = view._unified && view._unified.hits[0];
    const shippedAndDrawn = !!hit && hit.index === 3 && hit.drawIndex === 1;
    // A hidden row never answers, even right under the cursor.
    move(xAt(1.1), 4);
    const hiddenSkipped = text()[0] === "0";
    document.body.setAttribute("data-xy-filtered-probe", JSON.stringify({
      filtered, snapsVisibleRow, shippedAndDrawn, hiddenSkipped,
    }));
"""
    + _PROBE_CATCH % "data-xy-filtered-probe"
)


def test_category_filtered_rows_keep_answering(tmp_path: Path) -> None:
    chart = xy.scatter_chart(
        xy.scatter([0.0, 1.0, 2.0, 3.0], [1.0, 2.0, 3.0, 4.0], color=["A", "B", "B", "A"]),
        width=640,
        height=360,
        hover_mode="x unified",
    )
    result = _run(
        tmp_path,
        chart.to_html().replace(_RENDER_CALL, _FILTERED_PROBE),
        "data-xy-filtered-probe",
        label="unified hover category filter probe",
    )
    assert result == {key: True for key in result}, result


_HIDDEN_TOOLTIP_PROBE = (
    _PROBE_PRELUDE
    + """
    move(pxOf(3), 4);
    const hiddenOnHover = !shown();
    // A later frame reprojects the anchor; it must not reveal the box.
    view._drawNow();
    const hiddenAfterDraw = !shown();
    const spikeStillMarksX = spike().style.display === "block";
    const eventsStillFire = hovers.length === 1 && hovers[0].points.length === 3;
    document.body.setAttribute("data-xy-hidden-tooltip-probe", JSON.stringify({
      hiddenOnHover, hiddenAfterDraw, spikeStillMarksX, eventsStillFire,
    }));
"""
    + _PROBE_CATCH % "data-xy-hidden-tooltip-probe"
)


def test_hidden_tooltip_stays_hidden_in_unified_mode(tmp_path: Path) -> None:
    html = _weekly(xy.tooltip(show=False), hover_mode="x unified", hover=True).to_html()
    result = _run(
        tmp_path,
        html.replace(_RENDER_CALL, _HIDDEN_TOOLTIP_PROBE),
        "data-xy-hidden-tooltip-probe",
        label="unified hover hidden tooltip probe",
    )
    assert result == {key: True for key in result}, result


_KEYBOARD_PROBE = (
    _PROBE_PRELUDE
    + """
    move(pxOf(3), 4);
    const unifiedFirst = !!view._unified && text().length === 4;
    c.dispatchEvent(new KeyboardEvent("keydown", {
      key: "ArrowRight", bubbles: true, cancelable: true,
    }));
    const unifiedCleared = view._unified === null;
    const spikeHidden = spike().style.display === "none";
    const singlePoint = shown()
      && !view.tooltip.querySelector('[data-xy-slot="tooltip_swatch"]');
    // Back to the same snapped x: a fresh unified readout, not the stale
    // same-position fast path over keyboard content.
    move(pxOf(3), 8);
    const unifiedAgain = !!view._unified && text().length === 4
      && spike().style.display === "block";
    document.body.setAttribute("data-xy-keyboard-probe", JSON.stringify({
      unifiedFirst, unifiedCleared, spikeHidden, singlePoint, unifiedAgain,
    }));
"""
    + _PROBE_CATCH % "data-xy-keyboard-probe"
)


def test_keyboard_readout_replaces_unified_state(tmp_path: Path) -> None:
    result = _run(
        tmp_path,
        # Keyboard traversal walks point marks, so the series are scatters.
        _weekly(mark=xy.scatter, chart=xy.scatter_chart, hover_mode="x unified")
        .to_html()
        .replace(_RENDER_CALL, _KEYBOARD_PROBE),
        "data-xy-keyboard-probe",
        label="unified hover keyboard probe",
    )
    assert result == {key: True for key in result}, result


_REBUILD_PROBE = (
    _PROBE_PRELUDE
    + """
    move(pxOf(3), 4);
    const before = !!view._unified && shown();
    // A full payload swap retires every trace the readout points at.
    const swapped = view.updatePayload(view.spec, view._payload);
    const dropped = view._unified === null && view._hoverTarget === null && !shown()
      && spike().style.display === "none";
    view._destroyTransitionOldTraces();
    let drawOk = true;
    try { view._drawNow(); } catch (err) { drawOk = false; }
    move(pxOf(2), 4);
    const rebuilt = !!view._unified && text()[0] === "Wed"
      && view._unified.hits.every((h) => view.gpuTraces.includes(h.g));
    document.body.setAttribute("data-xy-rebuild-probe", JSON.stringify({
      before, swapped, dropped, drawOk, rebuilt,
    }));
"""
    + _PROBE_CATCH % "data-xy-rebuild-probe"
)


def test_payload_swap_drops_unified_hover(tmp_path: Path) -> None:
    result = _run(
        tmp_path,
        _weekly(mark=xy.scatter, chart=xy.scatter_chart, hover_mode="x unified")
        .to_html()
        .replace(_RENDER_CALL, _REBUILD_PROBE),
        "data-xy-rebuild-probe",
        label="unified hover payload swap probe",
    )
    assert result == {key: True for key in result}, result


_FALLBACK_PROBE = (
    _PROBE_PRELUDE
    + """
    move(pxOf(3), 4);
    const unified = !!view._unified;
    // Nothing eligible answers (every series legend-hidden): the readout
    // falls through, and its point highlights must be repainted away.
    for (const g of view.gpuTraces) g._legendHidden = true;
    let repaints = 0;
    const real = view._drawKeepPick.bind(view);
    view._drawKeepPick = () => { repaints += 1; real(); };
    move(pxOf(3), 8);
    const cleared = view._unified === null && !shown() && repaints >= 1;
    document.body.setAttribute("data-xy-fallback-probe", JSON.stringify({
      unified, cleared,
    }));
"""
    + _PROBE_CATCH % "data-xy-fallback-probe"
)


def test_fallback_repaints_away_unified_highlights(tmp_path: Path) -> None:
    result = _run(
        tmp_path,
        _weekly(mark=xy.scatter, chart=xy.scatter_chart, hover_mode="x unified")
        .to_html()
        .replace(_RENDER_CALL, _FALLBACK_PROBE),
        "data-xy-fallback-probe",
        label="unified hover fallback repaint probe",
    )
    assert result == {key: True for key in result}, result


_LATE_MODE_PROBE = (
    _PROBE_PRELUDE
    + """
    // Mounted closest (no crosshair lines), then switched to unified.
    const noLinesAtMount = spike() === null;
    view.interaction.hover_mode = "x unified";
    move(pxOf(3), 4);
    const spikeCreated = !!spike() && spike().style.display === "block";
    document.body.setAttribute("data-xy-late-mode-probe", JSON.stringify({
      noLinesAtMount, spikeCreated,
    }));
"""
    + _PROBE_CATCH % "data-xy-late-mode-probe"
)


def test_spike_lines_are_created_on_first_unified_use(tmp_path: Path) -> None:
    result = _run(
        tmp_path,
        _weekly(hover_mode="closest").to_html().replace(_RENDER_CALL, _LATE_MODE_PROBE),
        "data-xy-late-mode-probe",
        label="unified hover late mode probe",
    )
    assert result == {key: True for key in result}, result


_REVIEW_PROBE = (
    _PROBE_PRELUDE
    + """
    const at = (v) => view._projectDataPoint("x", "y", v, 0)[0] - view.plot.x;
    const low = view.plot.h - 2;

    // Two series 0.2 apart report the same rows on both sides of their
    // midpoint; the heading (the winner) must still follow the cursor.
    move(at(5.0) + 1, low);
    const headingA = text()[0];
    move(at(5.2) - 1, low);
    const headingB = text()[0];
    const winnerFollowsCursor = headingA === "5" && headingB === "5.2";

    // An author's swatch paint beats the series color.
    const swatch = view.tooltip.querySelector('[data-xy-slot="tooltip_swatch"]');
    const authorPaintWins = !!swatch
      && swatch.style.getPropertyValue("--xy-tooltip-swatch-paint").trim() === "rgb(1, 2, 3)";

    // At the left plot edge, A's nearest point (x=0.45) is scrolled out of
    // view; B's point inside the plot must still answer.
    move(0, low);
    const edgeHeading = view._unified ? text()[0] : null;
    const edgeKeepsUnified = edgeHeading === "0.6";

    // Kernel replies carry the canonical row index, which can differ from the
    // shipped one; the reply is matched by its sequence slot.
    const sent = [];
    view.comm = { send: (m) => sent.push(m) };
    move(at(9.8) - 1, low);
    let picks = sent.filter((m) => m.type === "pick");
    const winnerSlot = picks.findIndex((m) => m.silent !== true);
    const other = picks[1 - winnerSlot];
    view._onKernelMsg({ type: "pick_result", seq: other.seq,
      row: { trace: other.trace, index: other.index + 40, x: 9.6, y: 3.25 } }, []);
    const canonicalIndexRefines = text().some((t) => t.endsWith("3.25"));
    // A null reply for the winner leaves no row to call exact.
    const exactBefore = hovers.filter((d) => d.exact).length;
    view._onKernelMsg({ type: "pick_result", seq: picks[winnerSlot].seq, row: null }, []);
    const noExactWithoutWinner = hovers.filter((d) => d.exact).length === exactBefore;

    // A drag that starts while picks are in flight must stay dismissed.
    sent.length = 0;
    move(at(5.0) + 1, low);
    picks = sent.filter((m) => m.type === "pick");
    c.dispatchEvent(new PointerEvent("pointerdown", {
      clientX: r.left + at(5.0) + 1, clientY: r.top + low, button: 0, buttons: 1,
      pointerId: 1, bubbles: true, cancelable: true,
    }));
    const last = picks[picks.length - 1];
    view._onKernelMsg({ type: "pick_result", seq: last.seq,
      row: { trace: last.trace, index: last.index, x: 5.2, y: 5 } }, []);
    const dragStaysDismissed = !shown();

    document.body.setAttribute("data-xy-review-probe", JSON.stringify({
      winnerFollowsCursor, headingA, headingB, authorPaintWins, edgeKeepsUnified,
      edgeHeading, canonicalIndexRefines, noExactWithoutWinner, dragStaysDismissed,
    }));
"""
    + _PROBE_CATCH % "data-xy-review-probe"
)


def test_unified_review_edge_cases(tmp_path: Path) -> None:
    chart = xy.line_chart(
        xy.line([0.45, 5.0, 9.6], [1, 2, 3], name="A"),
        xy.line([0.6, 5.2, 9.8], [4, 5, 6], name="B"),
        xy.x_axis(domain=(0.5, 10.0)),
        width=640,
        height=360,
        hover=True,
        styles={"tooltip_swatch": {"--xy-tooltip-swatch-paint": "rgb(1, 2, 3)"}},
    )
    result = _run(
        tmp_path,
        chart.to_html().replace(_RENDER_CALL, _REVIEW_PROBE),
        "data-xy-review-probe",
        label="unified hover review probe",
    )
    checks = {k: v for k, v in result.items() if k not in {"headingA", "headingB", "edgeHeading"}}
    assert checks == {key: True for key in checks}, result


_SOURCE_KEYS_PROBE = (
    _PROBE_PRELUDE
    + """
    const at = (v) => view._projectDataPoint("x", "y", v, 0)[0] - view.plot.x;
    move(at(1), 4);
    document.body.setAttribute("data-xy-source-keys-probe", JSON.stringify({
      lines: text(),
    }));
"""
    + _PROBE_CATCH % "data-xy-source-keys-probe"
)


def test_unified_readout_honors_source_column_labels_and_formats(tmp_path: Path) -> None:
    # Line charts default to unified hover, so a tooltip keyed by the source
    # column (as the closest readout accepts) must keep naming and formatting
    # the unnamed series.
    data = {"day": [1, 2, 3], "revenue": [1.234, 2.5, 3.75]}
    chart = xy.line_chart(
        xy.line(x="day", y="revenue", data=data),
        xy.tooltip(labels={"revenue": "Revenue"}, format={"revenue": ".1f"}),
        width=640,
        height=360,
    )
    assert _mode(chart) == "x unified"
    result = _run(
        tmp_path,
        chart.to_html().replace(_RENDER_CALL, _SOURCE_KEYS_PROBE),
        "data-xy-source-keys-probe",
        label="unified hover source-key probe",
    )
    assert result["lines"] == ["1", "Revenue1.2"], result


_CLOSEST_CANONICAL_PROBE = (
    _PROBE_PRELUDE
    + """
    const sent = [];
    view.comm = { send: (m) => sent.push(m) };
    const [px, py] = view._projectDataPoint("x", "y", 2, 20);
    move(px - view.plot.x, py - view.plot.y);
    const pick = sent.find((m) => m.type === "pick");
    const before = text()[0];
    // The kernel answers with the canonical row: the NaN row 0 was dropped
    // from the shipped copy, so it is one past the shipped index.
    view._onKernelMsg({ type: "pick_result", seq: pick.seq,
      row: { trace: pick.trace, index: pick.index + 1, x: 2, y: 20 } }, []);
    document.body.setAttribute("data-xy-closest-canonical-probe", JSON.stringify({
      before, after: text()[0], shipped: pick.index,
    }));
"""
    + _PROBE_CATCH % "data-xy-closest-canonical-probe"
)


def test_closest_exact_reply_keeps_the_hovered_rows_fields(tmp_path: Path) -> None:
    # The kernel's canonical index can differ from the shipped one (NaN rows
    # are dropped before shipping, §19). The reply answers the current hover,
    # so a field resolved for the hovered row must not be re-read at the
    # canonical index, which names a different shipped row.
    data = {"day": [0, 1, 2, 3], "revenue": [float("nan"), 10.0, 20.0, 30.0]}
    chart = xy.line_chart(
        xy.line(x="day", y="revenue", data=data),
        xy.tooltip(title="{revenue}"),
        width=640,
        height=360,
        hover=True,
    )
    assert _mode(chart) is None
    result = _run(
        tmp_path,
        chart.to_html().replace(_RENDER_CALL, _CLOSEST_CANONICAL_PROBE),
        "data-xy-closest-canonical-probe",
        label="closest canonical-index probe",
    )
    assert result == {"before": "20", "after": "20", "shipped": 1}, result


def test_unified_readout_resolves_source_keys_per_series(tmp_path: Path) -> None:
    # Two unnamed series bind different source columns to "y"; each row must
    # take its own column's format and label, not the first alias for "y".
    data = {"day": [1, 2, 3], "revenue": [1234.0, 2000.0, 3000.0], "margin": [0.183, 0.2, 0.25]}
    chart = xy.line_chart(
        xy.line(x="day", y="revenue", data=data),
        xy.line(x="day", y="margin", data=data),
        xy.tooltip(
            labels={"revenue": "Revenue", "margin": "Margin"},
            format={"revenue": ",.0f", "margin": ".1%"},
        ),
        width=640,
        height=360,
    )
    result = _run(
        tmp_path,
        chart.to_html().replace(_RENDER_CALL, _SOURCE_KEYS_PROBE),
        "data-xy-source-keys-probe",
        label="unified hover per-series source-key probe",
    )
    assert result["lines"] == ["1", "Revenue1,234", "Margin18.3%"], result


_EDGE_NEIGHBOR_PROBE = (
    _PROBE_PRELUDE
    + """
    const at = (v) => view._projectDataPoint("x", "y", v, 0)[0] - view.plot.x;
    move(0, view.plot.h - 2);
    document.body.setAttribute("data-xy-edge-neighbor-probe", JSON.stringify({
      offPlot: at(-0.03), inPlot: at(0.17),
      unified: !!view._unified, heading: view._unified ? text()[0] : null,
    }));
"""
    + _PROBE_CATCH % "data-xy-edge-neighbor-probe"
)


@pytest.mark.parametrize("ordered", [True, False], ids=["sorted", "unsorted"])
def test_edge_snap_uses_the_series_in_plot_neighbor(tmp_path: Path, ordered: bool) -> None:
    # The cursor sits on the left plot edge. The series' nearest point is just
    # past that edge, but its next point is inside the plot and must answer
    # instead of the whole series dropping out of the readout.
    xs = [-0.03, 0.17, 5.0, 9.0]
    ys = [1.0, 2.0, 3.0, 4.0]
    if not ordered:
        xs, ys = xs[::-1], ys[::-1]
    chart = xy.line_chart(
        xy.line(xs, ys, name="A"),
        xy.x_axis(domain=(0.0, 10.0)),
        width=640,
        height=360,
    )
    result = _run(
        tmp_path,
        chart.to_html().replace(_RENDER_CALL, _EDGE_NEIGHBOR_PROBE),
        "data-xy-edge-neighbor-probe",
        label="unified hover edge-neighbor probe",
    )
    assert result["offPlot"] < -0.5 < 0.5 < result["inPlot"] < 20, result
    assert result["unified"] is True and result["heading"] == "0.17", result
