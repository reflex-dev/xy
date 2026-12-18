"""A pick addresses a drawn vertex, even if filtering or sampling changed its index."""

from __future__ import annotations

import numpy as np
import pytest

import xy
from xy.channel import ChannelCallbacks, handle_message
from xy.config import DECIMATION_THRESHOLD, SCATTER_DENSITY_THRESHOLD


def _values(meta, buffers):
    raw = np.frombuffer(buffers[meta["buf"]], dtype="<f4")
    return raw.astype(float) / meta["scale"] + meta["offset"]


@pytest.mark.parametrize("kind", ["line", "area", "error_band", "stem"])
def test_direct_path_and_stem_rows(kind):
    xs, ys = [1, 2, 3, 4], [np.nan, 12, np.inf, 14]
    args = [xs, ys, [11, 15, 15, 18]] if kind == "error_band" else [xs, ys]
    opts = {} if kind == "stem" else {"key": ["a", "b", "c", "d"]}
    fig = xy.chart(getattr(xy, kind)(*args, **opts)).figure()
    for stage in ("lazy", "built"):
        if stage == "built":
            assert fig.build_payload()[0]["traces"][0]["n_marks"] == 2
        rows = [fig.pick(0, i) for i in range(2)]
        assert [row["index"] for row in rows] == [1, 3]
        if kind == "stem":
            assert [row["y"] for row in rows] == [12, 14]
        else:
            assert [row["key"] for row in rows] == ["b", "d"]
        assert fig.pick(0, 2) is None


def test_ribbon_checks_both_ends_and_preserves_order():
    fig = xy.chart(
        xy.ribbon([np.nan, 1, 2], [4, 5, 6], [1, 2, 3], [3, 4, 5], [4, 5, 6], [6, 7, np.nan])
    ).figure()
    assert fig.pick(0, 0)["index"] == 1
    assert fig.build_payload()[0]["traces"][0]["n_marks"] == 1
    assert fig.pick(0, 0)["index"] == 1
    assert fig.pick(0, 1) is None


@pytest.mark.parametrize("n", [4, 5000])
@pytest.mark.parametrize("err", ["yerr", "xerr"])
def test_every_errorbar_segment_picks_its_point(n, err):
    x = np.arange(n, dtype=float)
    y = x + 5
    y[0] = np.nan
    f = xy.chart(
        xy.errorbar(x, y, key=x, cap_size=0.3, **{err: (np.ones(n), np.full(n, 2))})
    ).figure()
    assert f.pick(0, 0)["key"] != 0
    spec, bufs = f.build_payload_split(px_width=256)
    t = spec["traces"][0]
    assert t["tier"] == ("direct" if n == 4 else "decimated")
    per_role = t["n_marks"] // 3
    positions = f.to_shipped_indices(0, np.array([n - 1]))
    np.testing.assert_equal(positions, np.arange(1, 4) * per_role - 1)
    events = []
    axis = "x" if err == "yerr" else "y"
    a, b = [_values(spec["columns"][t[axis + k]], bufs) for k in ("0", "1")]
    for i in [0, *positions]:
        handle_message(
            f,
            dict(type="click", trace=0, index=i, drill_seq=t.get("drill_seq")),
            callbacks=ChannelCallbacks(on_click=events.append),
        )
        row = events[-1]
        assert row[axis] == pytest.approx((a[i] + b[i]) / 2)
        assert row["key"] == row["x"] == row["y"] - 5
    assert [r["key"] for r in events[1:]] == [n - 1] * 3
    assert f.pick(0, 3 * per_role) is None


def test_effective_scatter_tier_and_scale_filter_apply_before_display():
    polar = xy.polar_chart(xy.scatter([0, 1, 2], [1, 2, 3], density=True, key=list("abc"))).figure()
    log = xy.chart(
        xy.scatter([-1, 0, 3], [1, 2, 3], key=list("abc")), xy.x_axis(type_="log")
    ).figure()
    for fig, i, key in [(polar, 1, "b"), (log, 0, "c")]:
        assert fig.pick(0, i)["key"] == key
        assert fig.build_payload()[0]["traces"][0]["tier"] == "direct"
        assert fig.pick(0, i)["key"] == key


@pytest.mark.parametrize("kind", ["line", "area", "error_band"])
@pytest.mark.parametrize("span", [1.0, 1e-19, 10000.0])
def test_initial_and_refined_windows_include_duplicate_right_extrema(kind, span):
    x, y = np.linspace(0, span, 10001), np.zeros(10001)
    x[-2] = x[-1]
    y[-2:] = [99.0, 5.0]
    args = [x, np.full(len(x), -1.0), y] if kind == "error_band" else [x, y]
    fig = xy.chart(
        getattr(xy, kind)(*args, key=np.arange(len(x))), xy.x_axis(domain=(0, span))
    ).figure()
    spec, bufs = fig.build_payload_split(px_width=512)
    initial = _values(spec["columns"][spec["traces"][0]["y"]], bufs)
    assert len(initial) >= 512
    np.testing.assert_allclose(initial[-2:], [99, 5])
    assert fig.pick(0, len(initial) - 2)["key"] == 9999
    update, bufs = fig.decimate_view(0, span, 512)
    np.testing.assert_array_equal(_values(update["traces"][0]["y"], bufs), initial)


def test_logarithmic_windows_filter_before_reduction_and_keep_source_ids():
    x = np.arange(-11000.0, 1000.0)
    y = x.copy()
    y[11005] = 0.0
    fig = xy.chart(
        xy.line(x, y, key=x), xy.x_axis(type_="log", domain=(1, 100)), xy.y_axis(type_="log")
    ).figure()
    spec, bufs = fig.build_payload_split(px_width=512)
    initial = _values(spec["columns"][spec["traces"][0]["x"]], bufs)
    np.testing.assert_array_equal(initial, np.delete(np.arange(1, 101), 4))
    assert [fig.pick(0, i)["key"] for i in range(len(initial))] == initial.tolist()
    first, bufs = fig.decimate_view(1, 100, 512)
    np.testing.assert_array_equal(_values(first["traces"][0]["x"], bufs), initial)
    second = fig.decimate_view(90, 100, 512)[0]
    # The latest response, its predecessor and the retained overview coexist.
    for msg, expected in [(first, 6), (second, 94)]:
        seq = msg["traces"][0]["drill_seq"]
        assert fig.pick(0, 4, seq)["key"] == expected
        assert fig.pick(0, 4, seq + 1000) is None
    assert fig.pick(0, 4)["key"] == 6
    fig.append(0, [1001.0], [1001.0])
    assert fig.pick(0, 4, seq) is None


def test_append_crossing_into_density_retires_only_the_changed_trace_mapping():
    n = SCATTER_DENSITY_THRESHOLD
    x = np.arange(n, dtype=float)
    x[0] = np.nan
    chart = xy.chart(xy.scatter(x, np.ones(n)), xy.scatter([0], [1]))
    fig = chart.figure()
    assert fig.build_payload()[0]["traces"][0]["tier"] == "direct"
    assert chart.pick(0, 0)["index"] == 1

    update, _ = fig.append(0, [n], [1])
    assert update["spec"]["traces"][0]["tier"] == "density"
    assert chart.pick(0, 0) is None
    assert fig.to_shipped_indices(0, np.array([1])).size == 0

    reply, _ = fig.density_view(0, 0, 2, 0, 2, 512, 384)
    seq = reply["traces"][0]["drill_seq"]
    assert fig.pick(0, 0, seq)["index"] == 1
    chart.append(1, [1], [1])
    assert chart.pick(0, 0)["index"] == 1
    assert fig.pick(0, 0, seq)["index"] == 1
    chart.append(0, [n + 1], [1])
    assert chart.pick(0, 0) is None
    assert fig.pick(0, 0, seq) is None


@pytest.mark.parametrize("right", [4, 120000])
def test_unrelated_append_keeps_the_displayed_overview_in_the_full_payload(right):
    x = np.arange(30000.0)
    fig = xy.chart(xy.line(x, np.sin(x)), xy.scatter([0], [1])).figure()
    spec, buffers = fig.build_payload_split(px_width=100)
    line = spec["traces"][0]
    overview = _values(spec["columns"][line["x"]], buffers)
    first = fig.pick(0, 5)
    assert first["x"] == overview[5]

    update, buffers = fig.append(1, [right], [5])
    assert fig.pick(0, 5) == first
    spec = update["spec"]
    retained = spec["traces"][0]
    assert retained["decimation_px"] == line["decimation_px"]
    np.testing.assert_array_equal(_values(spec["columns"][retained["x"]], buffers), overview)


def test_export_and_inspection_preserve_drill_and_custom_width_overview():
    x = np.arange(300000.0)
    chart = xy.chart(xy.scatter(x, np.sin(x), density=True), xy.line(x, x), xy.scatter([1], [2]))
    fig = chart.figure()
    fig.build_payload(px_width=100)
    seq = fig.density_view(0, 100123, 100223, -1, 1, 512, 384)[0]["traces"][0]["drill_seq"]
    point = fig.pick(0, 0, seq)
    sample = fig.pick(1, 5)
    assert point and sample
    for action in [chart.memory_report, chart.to_svg, chart.to_png, chart.to_html]:
        action()
        assert fig.pick(0, 0, seq) == point
        assert fig.pick(1, 5) == sample
    chart.append(2, [4], [6])
    assert fig.pick(0, 0, seq) == point


@pytest.mark.parametrize("faceted", [False, True])
def test_standalone_html_is_independent_of_live_pick_history(faceted):
    from xy.facets import FacetGrid

    x = np.arange(12000.0)
    fig = xy.chart(xy.line(x, x), width=400, height=200).figure()
    document = FacetGrid([fig], ["A"], cols=1, width=400, height=200) if faceted else fig
    expected = document.to_html()
    fig.build_payload(px_width=128)
    sample = fig.pick(0, 1)
    assert sample is not None
    assert document.to_html() == expected
    assert fig.pick(0, 1) == sample


def test_memory_report_populates_the_color_cache_without_resetting_drill():
    x = np.arange(300000.0)
    fig = xy.chart(xy.scatter(x, np.sin(x), color=x, density=True)).figure()
    update, _ = fig.density_view(0, 100123, 100223, -1, 1, 512, 384)
    seq = update["traces"][0]["drill_seq"]
    active = fig.pick(0, 0, seq)
    trace = fig.traces[0]
    assert active and trace._bin_colors is None
    report = fig.memory_report()
    cache = trace._bin_colors
    assert cache is not None
    assert report["bin_color_bytes"] == len(x) + 256 * 4
    assert fig.memory_report()["bin_color_bytes"] == report["bin_color_bytes"]
    assert trace._bin_colors is cache
    assert fig.pick(0, 0, seq) == active


def test_only_wire_projections_stringify_wide_integer_keys_and_fields():
    ids = [2**53 - 1, 2**53, 2**53 + 1, -(2**53)]
    wire = [ids[0], *map(str, ids[1:])]
    data = {"x": range(4), "y": range(4), "id": ids}
    f = xy.chart(xy.scatter("x", "y", key="id", event_fields=["id"], data=data)).figure()
    events = []
    for i, expected in enumerate(wire):
        msg, _ = handle_message(
            f,
            dict(type="pick", trace=0, index=i),
            callbacks=ChannelCallbacks(on_hover=events.append),
        )
        assert msg["row"]["key"] == msg["row"]["fields"]["id"] == expected
        assert events[-1]["key"] == events[-1]["fields"]["id"] == ids[i]
    msg, _ = handle_message(f, dict(type="select", x0=-1, x1=4, y0=-1, y1=4, include_rows=True))
    assert [row["key"] for row in msg["rows"]] == wire
    assert [row["fields"]["id"] for row in msg["rows"]] == wire


@pytest.mark.parametrize("kind", ["line", "area", "error_band", "errorbar", "stem"])
def test_picks_follow_each_mounts_initial_width(kind):
    x = np.arange(12000.0)
    if kind == "errorbar":
        mark = xy.errorbar(x, x, yerr=np.ones(len(x)))
    elif kind == "error_band":
        mark = xy.error_band(x, x, x + 1)
    else:
        mark = getattr(xy, kind)(x, x)
    fig = xy.chart(mark).figure()

    def render(width):
        spec, buffers = fig.build_payload_split(px_width=width)
        trace = spec["traces"][0]
        column = trace["x0"] if kind in {"errorbar", "stem"} else trace["x"]
        x1 = _values(spec["columns"][column], buffers)[1]
        return trace.get("drill_seq"), x1

    wide, first = render(8192)
    narrow, second = render(320)
    assert first != second
    for seq, displayed in [(wide, first), (narrow, second)]:
        request = dict(trace=0, index=1, drill_seq=seq)
        result, _ = handle_message(fig, dict(type="pick", **request))
        assert result["row"]["x"] == displayed
        clicks = []
        handle_message(
            fig, dict(type="click", **request), callbacks=ChannelCallbacks(on_click=clicks.append)
        )
        assert clicks[0]["x"] == displayed
    assert fig.pick(0, 1)["x"] == second
    ambiguous, _ = handle_message(fig, dict(type="pick", trace=0, index=1))
    assert ambiguous["row"] is None


def test_overview_picks_survive_refinement_but_expire_on_eviction_and_append():
    from xy.config import DRILL_HISTORY_KEEP

    x = np.arange(12000.0)
    fig = xy.chart(xy.line(x, x)).figure()

    def render(width):
        return fig.build_payload(px_width=width)[0]["traces"][0]["drill_seq"]

    first = render(8192)
    assert render(8192) == first
    for i in range(DRILL_HISTORY_KEEP + 1):
        fig.decimate_view(i, i + 100, 256)
        fig._export_copy().build_payload(px_width=300 + i)
    assert fig.pick(0, 1, first)["x"] == 1
    for width in range(300, 300 + DRILL_HISTORY_KEEP):
        current = render(width)
    assert fig.pick(0, 1, first) is None
    assert fig.pick(0, 1, current) is not None
    fig.append(0, [12000], [12000])
    assert fig.pick(0, 1, current) is None


def test_browser_echoes_overview_id_on_hover_and_fallback(tmp_path):
    from conftest import probe_document, run_browser_probe
    from xy.export import find_chromium

    chromium = find_chromium()
    if not chromium:
        pytest.skip("Chromium unavailable")
    x = np.arange(12000.0)
    chart = xy.chart(xy.line(x, x))
    script = """
    <script>
    const v = window.__fcProbeView;
    v._drawNow();
    const g = v.gpuTraces[0], requests = [];
    v.comm = {send: msg => {if (msg.type === "pick") requests.push(msg.drill_seq)}};
    const pick = () => v._showTooltip({g: v._coveringTrace(g), trace: 0, index: 1}, 50, 50);
    pick();
    g._decimatedRefined = true;
    g._decimatedWindow = [100, 200];
    g._m4Seq = 999;
    pick();
    document.body.setAttribute("data-overview", JSON.stringify({
        expected: g.trace.drill_seq, requests,
    }));
    </script>
    """
    result = run_browser_probe(
        chromium,
        probe_document(chart, script),
        tmp_path / "overview.html",
        "data-overview",
        label="M4 overview picks",
    )
    assert result.get("expected") is not None
    assert result["requests"] == [result["expected"]] * 2


@pytest.mark.parametrize(
    "kind, count", [("line", DECIMATION_THRESHOLD), ("scatter", SCATTER_DENSITY_THRESHOLD)]
)
def test_queued_direct_hit_cannot_pick_from_a_new_subset(kind, count):
    x = np.arange(count, dtype=float)
    fig = xy.chart(getattr(xy, kind)(x, x.copy(), key=x)).figure()
    spec, _ = fig.build_payload_split(px_width=100)
    assert spec["traces"][0]["tier"] == "direct"
    queued = dict(trace=0, index=1)
    assert handle_message(fig, dict(type="pick", **queued))[0]["row"]["key"] == 1

    update, _ = fig.append(0, [count], [count])
    if kind == "scatter":
        update, _ = fig.density_view(0, 100000, 100100, 100000, 100100, 512, 384)
        trace = update["traces"][0]
    else:
        trace = update["spec"]["traces"][0]
    current = fig.pick(0, 1)
    assert current["key"] != 1

    events = []
    callbacks = ChannelCallbacks(on_click=events.append, on_hover=events.append)
    handle_message(fig, dict(type="click", **queued), callbacks=callbacks)
    stale, _ = handle_message(fig, dict(type="pick", **queued), callbacks=callbacks)
    assert events == []
    assert stale["row"] is None

    request = dict(**queued, drill_seq=trace["drill_seq"])
    handle_message(fig, dict(type="click", **request), callbacks=callbacks)
    fresh, _ = handle_message(fig, dict(type="pick", **request), callbacks=callbacks)
    assert events == [current, current]
    assert fresh["row"]["key"] == current["key"]
