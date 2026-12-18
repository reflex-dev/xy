"""A pick addresses a drawn vertex, even if filtering or sampling changed its index."""

from __future__ import annotations

import numpy as np
import pytest

import xy
from xy.channel import ChannelCallbacks, handle_message
from xy.config import SCATTER_DENSITY_THRESHOLD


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
            dict(type="click", trace=0, index=i),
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
