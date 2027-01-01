"""Regression contracts for mark calculations and recovery after rejected inputs."""

import math

import numpy as np
import pytest

import xy


@pytest.mark.parametrize("bins", [2, [0, 0.5, 1]])
def test_zero_mass_density_is_undefined_for_both_bin_forms(bins):
    with pytest.raises(ValueError):
        xy.chart(xy.histogram([5.0], bins=bins, range=(0, 1), density=True)).figure()
    counts = xy.chart(xy.histogram([5.0], bins=bins, range=(0, 1))).figure().traces[0]
    np.testing.assert_array_equal(counts.y1.values, [0, 0])


@pytest.mark.parametrize("mark", [xy.box, xy.violin])
@pytest.mark.parametrize("orientation", ["horizontal", "vertical"])
@pytest.mark.parametrize("columns", [True, False])
def test_position_axis_owns_distribution_categories(mark, orientation, columns):
    labels = ["cold", "warm"]
    options = {"orientation": orientation}
    if columns:
        layer = mark([[2, 3], [4, 5]], x=labels, **options)
    else:
        layer = mark([2, 3, 4, 5], group=["cold", "cold", "warm", "warm"], **options)
    spec, _ = xy.chart(layer).figure().build_payload()
    position, value = ("y_axis", "x_axis") if orientation == "horizontal" else ("x_axis", "y_axis")
    assert spec[position]["categories"] == labels
    assert spec[value]["kind"] == "linear"


@pytest.mark.parametrize("bins", [4, 5, 8])
def test_kernel_coverage_matches_the_requested_violin_bins(bins):
    trace = xy.chart(xy.violin([0, 1, 2, 3], bins=bins)).figure().traces[0]
    assert len(trace.x0.values) == len(trace.y0.values) == bins
    np.testing.assert_allclose(
        trace.x1.values - trace.x0.values, (trace.x1.values - trace.x0.values)[::-1]
    )


def test_single_bar_series_keeps_its_name():
    fig = xy.chart(xy.bar(["H1", "H2"], [[5, 6]], series=["Actual"]), xy.legend()).figure()
    assert fig.build_payload()[0]["traces"][0]["name"] == "Actual"


@pytest.mark.parametrize("missing", [np.inf, -np.inf, np.nan])
@pytest.mark.parametrize("mode", ["stacked", "normalized"])
def test_nonfinite_bar_segment_does_not_hide_neighbors(missing, mode):
    values = [[missing, 1], [1, 1], [2, 4]]
    fig = xy.chart(xy.bar(["A", "B"], values, mode=mode)).figure()
    assert [t["n_marks"] for t in fig.build_payload()[0]["traces"]] == [1, 2, 2]
    assert fig.traces[2].y1.values[0] == pytest.approx(3 if mode == "stacked" else 1)


@pytest.mark.parametrize("weight", [1e-320, 1, 1e308])
def test_normalization_preserves_equal_shares_from_finite_weights(weight):
    bars = xy.chart(xy.bar(["A", "B"], [[weight, 1], [weight, 3]], mode="normalized"))
    first, second = bars.figure().traces
    np.testing.assert_allclose(first.y1.values, [0.5, 0.25])
    np.testing.assert_allclose(second.y1.values, [1, 1])
    pie = xy.pie_chart(["A", "B"], [weight, weight]).figure().build_payload()[0]
    assert [t["bar"]["width"] for t in pie["traces"]] == [180, 180]
    links = xy.sankey_chart([("A", "C", weight), ("B", "D", weight)]).figure().traces[0]
    np.testing.assert_allclose(links.y1.values - links.y0.values, [0.49, 0.49])
    assert links.tooltip_rows[0]["value"] == weight


@pytest.mark.parametrize("layers,width", [(3, 0.4), (51, 0.02), (4, 0.25)])
def test_sankey_refuses_nodes_that_leave_no_space_for_links(layers, width):
    with pytest.raises(ValueError, match="node_width"):
        xy.sankey_chart([(i, i + 1, 1) for i in range(layers - 1)], node_width=width).figure()


@pytest.mark.parametrize("unit,turn", [(None, 360.0), ("radians", 2 * math.pi)])
def test_cosmetic_axis_changes_preserve_the_compass_and_one_full_turn(unit, turn):
    axis = xy.theta_axis(label="Bearing", unit=unit)
    pie = xy.pie_chart(["A", "B"], [1, 1], axis)
    rose = xy.wind_rose([0, 90, 270], [1, 2, 3], axis, sectors=4, speed_bins=[4])
    for chart in [pie, rose]:
        spec, _ = chart.figure().build_payload()
        theta = spec["x_axis"]
        assert theta["theta_zero"] == "N"
        assert theta["theta_direction"] == "clockwise"
        assert theta["range"] == pytest.approx([0, turn])
        assert sum(t["bar"]["width"] * t["n_marks"] for t in spec["traces"]) == pytest.approx(turn)
    assert pie.figure().traces[0].name.endswith("(50%)")


def test_wind_rose_exact_pick_reports_height_separately_from_geometry():
    rose = xy.wind_rose([0, 0, 0], [1, 1, 9], sectors=4, speed_bins=[2, 10])
    assert [t.y1.values[0] for t in rose.figure().traces] == [2, 3]
    assert [rose.pick(i, 0)["y"] for i in range(2)] == [2, 1]
    # An ordinary floating bar keeps its endpoint readout.
    assert xy.chart(xy.bar([0], [1], base=2)).pick(0, 0)["y"] == 3


@pytest.mark.parametrize("fill", [True, False])
def test_radar_seam_reuses_the_first_baseline_and_key(fill):
    chart = xy.radar_chart(
        ["A", "B", "C"],
        xy.area([2, 3, 4], base=[0.1, 0.2, 0.3], key=["a", "b", "c"]),
        xy.animation(match="key"),
        fill=fill,
    )
    trace = chart.figure().traces[0]
    assert [chart.pick(0, i)["key"] for i in range(4)] == ["a", "b", "c", "a"]
    assert len(np.unique(trace.transition_keys, axis=0)) == 4
    if fill:
        np.testing.assert_allclose(trace.base.values, [0.1, 0.2, 0.3, 0.1])
    chart.figure().build_payload()
    with pytest.raises(ValueError, match=r"unique|duplicate"):
        xy.radar_chart(["A", "B", "C"], xy.line([2, 3, 4], key=["a", "b", "a"])).figure()


@pytest.mark.parametrize(
    "method,options",
    [
        ("line", dict(x=[1], y=[1, 2])),
        ("stem", dict(x=[1], y=[1, 2])),
        ("area", dict(x=[1, 2], y=[3, 4], base=[1])),
        ("bar", dict(x=[1, 2], y=[[1, 2], [3, 4]], opacity=3)),
        ("scatter", dict(x=[1], y=[2], symbol="unknown")),
    ],
)
def test_rejected_mark_preserves_palette_for_retry(method, options):
    fig = xy.chart(xy.line([1, 2], [3, 4])).figure()
    for _ in range(2):
        with pytest.raises(ValueError):
            getattr(fig, method)(**options)
    fig.line([1, 2], [3, 4])
    assert len(fig.traces) == 2
    assert fig.traces[1].style["color"] == fig.palette_color(1)


def test_rejected_style_update_is_atomic():
    fig = xy.chart(xy.scatter([0], [1])).figure()
    fig.set_mark_style(hover={"color": "blue"})
    for _ in range(2):
        with pytest.raises(ValueError):
            fig.set_mark_style(hover={"color": "red"}, selected={"color": "#f9731"})
        assert fig.mark_style["hover"]["color"] == "blue"
    fig.set_mark_style(hover={"color": "red"}, selected={"color": "#ff9731"})
    assert fig.mark_style["hover"]["color"] == "red"


def test_cdf_with_rounded_bin_widths_matches_explicit_edges():
    lo, hi = 1.7e18, 1.7e18 + 1024
    data = [lo + 256] * 3
    edges = np.linspace(lo, hi, 4)
    for bins in (3, edges):
        layer = xy.histogram(data, bins=bins, range=(lo, hi), density=True, cumulative=True)
        trace = xy.chart(layer).figure().traces[0]
        np.testing.assert_array_equal(trace.y1.values, [0, 1, 1])
