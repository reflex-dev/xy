"""Curved links (`xy.links`) and scatter dodge (`xy.scatter(dodge=...)`).

The link geometry contract and the scatter dodge contract live in
spec/api/chart-kind-contract.md. These tests pin the wire shape, the shared
flattening, the exporters' agreement with it, and the dodge layout's
determinism, size awareness and band bounds. Browser rendering, hover and
printing are covered by tests/test_print_and_links_browser.py.
"""

from __future__ import annotations

import io
import re

import numpy as np
import pytest

import xy
from xy import _dodge, interaction
from xy._linkgeom import LINK_STEPS, link_controls, link_points
from xy._svg import _column


def _payload_columns(spec, blob, trace):
    cols = spec["columns"]
    return {key: _column(blob, cols[trace[key]]) for key in ("x0", "y0", "x1", "y1")}


def _trace(spec, kind):
    return next(t for t in spec["traces"] if t["kind"] == kind)


# -- link geometry ----------------------------------------------------------


def test_link_controls_follow_the_contract():
    x0, y0, x1, y1 = (np.array([v]) for v in (0.0, 0.0, 10.0, 4.0))
    c1x, c1y, c2x, c2y = link_controls(x0, y0, x1, y1, curve="vertical", bend=0.5)
    assert (c1x[0], c1y[0], c2x[0], c2y[0]) == (0.0, 2.0, 10.0, 2.0)
    c1x, c1y, c2x, c2y = link_controls(x0, y0, x1, y1, curve="horizontal", bend=0.25)
    assert (c1x[0], c1y[0], c2x[0], c2y[0]) == (2.5, 0.0, 7.5, 4.0)
    c1x, c1y, c2x, c2y = link_controls(x0, y0, x1, y1, curve="straight", bend=0.5)
    assert (c1x[0], c1y[0], c2x[0], c2y[0]) == (0.0, 0.0, 10.0, 4.0)


def test_link_points_pin_endpoints_and_leave_vertically():
    xs, ys = link_points(
        np.array([1.0]),
        np.array([0.0]),
        np.array([9.0]),
        np.array([3.0]),
        curve="vertical",
        bend=0.5,
        steps=8,
    )
    assert xs.shape == (1, 9)
    assert (xs[0, 0], ys[0, 0], xs[0, -1], ys[0, -1]) == (1.0, 0.0, 9.0, 3.0)
    # A vertical tangent at both ends: the first chord moves far more in y
    # than in x, and the curve is point-symmetric about its midpoint.
    assert abs(xs[0, 1] - xs[0, 0]) < abs(ys[0, 1] - ys[0, 0])
    assert xs[0, 4] == pytest.approx(5.0)
    assert ys[0, 4] == pytest.approx(1.5)


def _links_chart(**kw):
    x0 = np.array(["2025-01-10", "2025-03-01", "2025-05-01"], dtype="datetime64[D]")
    x1 = np.array(["2025-06-10", "2025-09-01", "2025-10-01"], dtype="datetime64[D]")
    return xy.links_chart(
        xy.links(x0, ["a", "b", "a"], x1, ["c", "c", "b"], **kw),
        width=640,
        height=320,
    )


def test_links_payload_ships_flattened_rows_on_time_and_category_axes():
    fig = _links_chart(width=[1.0, 2.0, 3.0]).figure()
    assert fig._axis_kind("x") == "time"
    assert fig._axis_kind("y") == "category"
    spec, blob = fig.build_payload()
    t = _trace(spec, "links")
    assert t["tier"] == "direct"
    assert t["n_points"] == 3
    assert t["n_marks"] == 3 * LINK_STEPS
    assert t["link"] == {"curve": "vertical", "bend": 0.5, "steps": LINK_STEPS, "rows": 3}
    cols = _payload_columns(spec, blob, t)
    trace = fig.traces[0]
    for row in range(3):
        first, last = row * LINK_STEPS, row * LINK_STEPS + LINK_STEPS - 1
        # f32 offset encoding: compare at f32 resolution of the encoded span.
        assert cols["x0"][first] == pytest.approx(trace.x0.values[row], abs=86_400_000)
        assert cols["y0"][first] == pytest.approx(trace.y0.values[row], abs=1e-4)
        assert cols["x1"][last] == pytest.approx(trace.x1.values[row], abs=86_400_000)
        assert cols["y1"][last] == pytest.approx(trace.y1.values[row], abs=1e-4)
        # Consecutive chords join: segment k ends where k + 1 starts.
        assert np.allclose(cols["x1"][first:last], cols["x0"][first + 1 : last + 1])
    # The per-link width channel is expanded to every chord of its row.
    widths = spec["columns"][t["channels"]["width"]["buf"]]
    assert widths["len"] == 3 * LINK_STEPS


def test_straight_links_ship_one_segment_per_row():
    fig = _links_chart(curve="straight").figure()
    spec, _blob = fig.build_payload()
    t = _trace(spec, "links")
    assert t["link"]["steps"] == 1
    assert t["n_marks"] == 3


def test_links_curve_is_a_cubic_in_axis_transformed_space():
    fig = xy.links_chart(
        xy.links([1.0], [1.0], [100.0], [1000.0]),
        xy.x_axis(type_="log"),
        xy.y_axis(type_="log"),
    ).figure()
    spec, blob = fig.build_payload()
    cols = _payload_columns(spec, blob, _trace(spec, "links"))
    xs = np.log10(np.append(cols["x0"], cols["x1"][-1]))
    ys = np.log10(np.append(cols["y0"], cols["y1"][-1]))
    ref_x, ref_y = link_points(
        np.array([0.0]),
        np.array([0.0]),
        np.array([2.0]),
        np.array([3.0]),
        curve="vertical",
        bend=0.5,
    )
    assert np.allclose(xs, ref_x[0], atol=1e-4)
    assert np.allclose(ys, ref_y[0], atol=1e-4)


def test_links_hover_index_is_the_link_row():
    fig = xy.links_chart(
        xy.links([0.0, np.nan, 2.0], [0.0, 1.0, 0.0], [1.0, 2.0, 3.0], [1.0, 2.0, 1.0])
    ).figure()
    before = fig.pick(0, 1)
    assert before is not None and before["x"] == 2.0
    spec, _blob = fig.build_payload()
    t = _trace(spec, "links")
    assert t["link"]["rows"] == 2
    # The client reports the shipped row; the non-finite row is skipped.
    row = interaction.pick(fig, 0, 1)
    assert row is not None
    assert (row["x"], row["y"]) == (2.0, 0.0)


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"curve": "arc"}, "links curve"),
        ({"bend": 1.5}, "links bend"),
        ({"bend": float("nan")}, "links bend"),
    ],
)
def test_links_validate_their_options(kwargs, message):
    with pytest.raises(ValueError, match=message):
        xy.links_chart(xy.links([0.0], [0.0], [1.0], [1.0], **kwargs)).figure()


def test_links_refuse_mixed_datetime_and_numeric_ends():
    with pytest.raises(ValueError, match="x0 and x1"):
        xy.links_chart(
            xy.links(np.array(["2025-01-01"], dtype="datetime64[D]"), [0.0], [5.0], [1.0])
        ).figure()


def test_links_svg_emits_one_true_cubic_per_link():
    svg = _links_chart(color="#c33").to_svg()
    paths = re.findall(
        r'<path d="M([-\d.]+),([-\d.]+)C([-\d.]+),([-\d.]+) ([-\d.]+),([-\d.]+) ([-\d.]+),([-\d.]+)"',
        svg,
    )
    assert len(paths) == 3
    for mx, my, c1x, c1y, c2x, c2y, ex, ey in (map(float, p) for p in paths):
        # Vertical curve: control points share their own end's x, and sit
        # halfway (bend 0.5) between the two ends' pixel y.
        assert c1x == pytest.approx(mx, abs=0.01)
        assert c2x == pytest.approx(ex, abs=0.01)
        assert c1y == pytest.approx(my + (ey - my) / 2, abs=0.02)
        assert c2y == pytest.approx(c1y, abs=0.02)


def test_links_render_in_native_png():
    from PIL import Image

    png = _links_chart(color="#cc3333", width=4).to_png()
    image = np.asarray(Image.open(io.BytesIO(png)).convert("RGB")).astype(int)
    red = (image[..., 0] > 170) & (image[..., 1] < 90) & (image[..., 2] < 90)
    assert red.sum() > 500


# -- dodge --------------------------------------------------------------------


def test_dodge_offsets_spread_a_cluster_symmetrically_in_run_order():
    out = _dodge.dodge_offsets(
        np.array([0.0, 1.0, 2.0, 50.0]),
        np.zeros(4),
        np.full(4, 10.0),
        run_px_per_unit=1.0,
        lane_px_per_unit=100.0,
        lane_screen_sign=1.0,
    )
    # Three touching neighbours stack 10 px apart, centred; the far point stays.
    assert out * 100.0 == pytest.approx([-10.0, 0.0, 10.0, 0.0])


def test_dodge_offsets_are_size_aware():
    run = np.array([0.0, 12.0])
    small = _dodge.dodge_offsets(
        run, np.zeros(2), np.full(2, 10.0), run_px_per_unit=1.0, lane_px_per_unit=100.0
    )
    large = _dodge.dodge_offsets(
        run, np.zeros(2), np.full(2, 30.0), run_px_per_unit=1.0, lane_px_per_unit=100.0
    )
    assert np.all(small == 0.0)  # 12 px apart, radii 5 + 5: no overlap
    assert large * 100.0 == pytest.approx([-15.0, 15.0])  # radii 15 + 15


def test_dodge_offsets_stay_inside_the_band():
    run = np.zeros(20)
    out = _dodge.dodge_offsets(
        run, np.zeros(20), np.full(20, 30.0), run_px_per_unit=1.0, lane_px_per_unit=50.0, spread=0.8
    )
    assert out.max() - out.min() == pytest.approx(0.8)


def test_dodge_offsets_are_deterministic_and_skip_nonfinite_rows():
    run = np.array([0.0, 0.0, np.nan, 0.0])
    lane = np.array([1.0, 1.0, 1.0, 2.0])
    first = _dodge.dodge_offsets(
        run, lane, np.full(4, 10.0), run_px_per_unit=1.0, lane_px_per_unit=100.0
    )
    again = _dodge.dodge_offsets(
        run, lane, np.full(4, 10.0), run_px_per_unit=1.0, lane_px_per_unit=100.0
    )
    assert np.array_equal(first, again)
    assert first[2] == 0.0  # non-finite run
    assert first[3] == 0.0  # alone in its lane
    assert first[0] == -first[1] != 0.0  # ties keep input order


def _timeline(**scatter_kw):
    day = np.array(["2025-01-01", "2025-01-03", "2025-01-05", "2025-08-01"], dtype="datetime64[D]")
    return xy.scatter_chart(
        xy.scatter(day, ["Wins"] * 4, size=[1.0, 4.0, 2.0, 3.0], size_range=(10, 30), **scatter_kw),
        xy.links([np.datetime64("2024-06-01")], ["Meetings"], [day[1]], ["Wins"]),
        xy.scatter([np.datetime64("2024-06-01")], ["Meetings"]),
        width=900,
        height=300,
    )


def test_dodge_ships_offsets_but_keeps_canonical_rows():
    fig = _timeline(dodge="y").figure()
    spec, blob = fig.build_payload()
    t = _trace(spec, "scatter")
    assert t["dodge"] == {"axis": "y", "spread": 0.8}
    shipped = _column(blob, spec["columns"][t["y"]])
    canonical = fig.traces[0].y.values
    offsets = fig._dodge_layout(fig.traces[0], 900)
    assert np.allclose(shipped, canonical + offsets, atol=1e-5)
    assert np.count_nonzero(offsets[:3]) >= 2 and offsets[3] == 0.0
    # The exact readout still names the lane, not the dodged position.
    assert interaction.pick(fig, 0, 1)["y"] == canonical[1]
    # The lane axis autorange keeps the outer lane's stack in view.
    lo, hi = sorted(fig._range("y"))
    lanes = fig.traces[2].y.values  # the other lane, from the undodged scatter
    assert lo <= min(canonical.min(), lanes.min()) - 0.4
    assert hi >= max(canonical.max(), lanes.max()) + 0.4


def test_dodge_orders_the_earliest_member_first_on_screen():
    fig = _timeline(dodge="y").figure()
    offsets = fig._dodge_layout(fig.traces[0], 900)
    ascending = fig._range("y")[1] > fig._range("y")[0]
    earliest = offsets[0] if ascending else -offsets[0]
    assert earliest > 0  # larger y draws higher on an ascending axis


def test_dodge_reversed_axis_keeps_the_earliest_member_on_top():
    fig = xy.scatter_chart(
        xy.scatter([0.0, 0.1, 50.0], ["a", "a", "b"], size=20, dodge="y"),
        xy.y_axis(reverse=True),
        width=600,
        height=300,
    ).figure()
    offsets = fig._dodge_layout(fig.traces[0], 600)
    assert offsets[0] < 0 < offsets[1]


def test_links_follow_the_dodged_point_they_end_on():
    fig = _timeline(dodge="y").figure()
    spec, blob = fig.build_payload()
    offsets = fig._dodge_layout(fig.traces[0], 900)
    cols = _payload_columns(spec, blob, _trace(spec, "links"))
    end_y = cols["y1"][LINK_STEPS - 1]
    assert end_y == pytest.approx(fig.traces[0].y.values[1] + offsets[1], abs=1e-5)


def test_dodge_x_spreads_along_a_categorical_x_axis():
    fig = xy.scatter_chart(
        xy.scatter(["a", "a", "b"], [0.0, 0.05, 20.0], size=20, dodge="x"),
        width=600,
        height=300,
    ).figure()
    offsets = fig._dodge_layout(fig.traces[0], 600)
    assert offsets[0] != 0.0 and offsets[0] == -offsets[1] and offsets[2] == 0.0


def test_dodge_svg_and_png_draw_the_shipped_layout():
    from test_png_export import _decode_rgba  # noqa: PLC0415
    from xy._svg import _axis_scales, layout  # noqa: PLC0415

    chart = _timeline(dodge="y", color="#ff0000", opacity=1.0)
    fig = chart.figure()
    spec, blob = fig.build_payload()
    trace = _trace(spec, "scatter")
    shipped_y = _column(blob, spec["columns"][trace["y"]])
    shipped_x = _column(blob, spec["columns"][trace["x"]])
    assert len({round(float(v), 4) for v in shipped_y}) >= 3  # the cluster left the centre
    _w, _h, _compact, plot = layout(spec)
    _xs, _ys, sx, sy = _axis_scales(spec, plot)[:4]
    # `_column` returns decoded values, exactly what the exporters project.
    expected = sorted(
        (round(float(sx(float(x))), 1), round(float(sy(float(y))), 1))
        for x, y in zip(shipped_x, shipped_y, strict=True)
    )
    # SVG: every marker centre is the shipped (dodged) position, not the lane.
    circles = sorted(
        (round(float(cx), 1), round(float(cy), 1))
        for cx, cy in re.findall(
            r'<circle[^>]*\bcx="([0-9.\-]+)"[^>]*\bcy="([0-9.\-]+)"', chart.to_svg()
        )
        if any(abs(float(cy) - e[1]) < 0.6 and abs(float(cx) - e[0]) < 0.6 for e in expected)
    )
    assert len(circles) == len(expected)
    # Native PNG: the marker colour is under every shipped centre.
    rgba = _decode_rgba(chart.to_png(scale=1.0))
    for x, y in expected:
        r, g, b = (int(c) for c in rgba[int(round(y)), int(round(x)), :3])
        assert r > 200 and g < 80 and b < 80, (x, y, (r, g, b))


def test_dodge_clusters_chain_through_a_large_marker():
    # Run positions 30, 35, 45 px with diameters 40, 2, 2: the large first
    # disc reaches past the second marker to the third, so all three move.
    out = _dodge.dodge_offsets(
        np.array([30.0, 35.0, 45.0]),
        np.zeros(3),
        np.array([40.0, 2.0, 2.0]),
        run_px_per_unit=1.0,
        lane_px_per_unit=100.0,
    )
    assert np.all(out != 0.0)


def test_dodge_keeps_touching_gaps_when_the_stack_fits():
    # Diameters 20, 2, 2 in a 16 px band would overflow; in a 100 px band the
    # stack (11 + 2 = 13 px) fits, so neighbours touch exactly.
    out = _dodge.dodge_offsets(
        np.zeros(3),
        np.zeros(3),
        np.array([20.0, 2.0, 2.0]),
        run_px_per_unit=1.0,
        lane_px_per_unit=100.0,
    )
    assert np.diff(out * 100.0) == pytest.approx([11.0, 2.0])
    # Overflowing: every gap is the band share, so the cluster spans the band.
    tight = _dodge.dodge_offsets(
        np.zeros(3),
        np.zeros(3),
        np.array([20.0, 2.0, 2.0]),
        run_px_per_unit=1.0,
        lane_px_per_unit=10.0,
        spread=0.8,
    )
    assert np.diff(tight * 10.0) == pytest.approx([4.0, 4.0])


def test_full_band_dodge_never_reaches_the_neighbouring_lane():
    out = _dodge.dodge_offsets(
        np.zeros(5),
        np.zeros(5),
        np.full(5, 30.0),
        run_px_per_unit=1.0,
        lane_px_per_unit=20.0,
        spread=1.0,
    )
    assert np.abs(out).max() < 0.5  # rounds to its own lane, not the next


def test_non_finite_sizes_dodge_at_the_minimum_diameter():
    channel = xy.channels.SizeChannel(
        mode="continuous", values=np.array([1.0, np.inf]), domain=(1.0, 2.0), range_px=(4.0, 20.0)
    )
    assert _dodge.size_diameters(channel, 2).tolist() == [4.0, 4.0]


def test_dodge_spread_travels_only_with_dodge():
    assert "dodge_spread" not in xy.scatter([0.0], ["a"], dodge_spread=0.5).props
    assert xy.scatter([0.0], ["a"], dodge="y", dodge_spread=0.5).props["dodge_spread"] == 0.5


def test_dodge_layout_reserves_the_title_and_compact_gutters():
    plain = xy.scatter_chart(xy.scatter([0.0], ["a"]), width=900, height=200).figure()
    titled = xy.scatter_chart(xy.scatter([0.0], ["a"]), width=900, height=200, title="T").figure()
    compact = xy.scatter_chart(xy.scatter([0.0], ["a"]), width=400, height=200).figure()
    assert titled._nominal_plot_size(0)[1] < plain._nominal_plot_size(0)[1]
    assert compact._nominal_plot_size(0) == (400 - 46 - 8, 200 - 6 - 36)


def test_link_anchor_keeps_a_centred_member_and_matches_original_coordinates():
    # Three coincident points: the centred member's offset is 0, and the link
    # ending on (0, "a") must stay on it, not jump to a later duplicate.
    fig = xy.scatter_chart(
        xy.scatter([0.0, -0.001, 0.0], ["a", "a", "a"], size=10, dodge="y"),
        xy.links([5.0], ["a"], [0.0], ["a"]),
        width=600,
        height=200,
    ).figure()
    spec, blob = fig.build_payload()
    offsets = fig._dodge_layout(fig.traces[0], 600)
    cols = _payload_columns(spec, blob, _trace(spec, "links"))
    first_row = int(np.flatnonzero(fig.traces[0].x.values == 0.0)[0])
    assert cols["y1"][LINK_STEPS - 1] == pytest.approx(
        fig.traces[0].y.values[first_row] + offsets[first_row], abs=1e-5
    )


def test_huge_link_spans_encode_finitely():
    spec, blob = xy.links_chart(xy.links([0.0], [0.0], [1e40], [1.0])).figure().build_payload()
    cols = _payload_columns(spec, blob, _trace(spec, "links"))
    # The link must be emitted (an empty column is vacuously finite).
    assert len(cols["x0"]) == LINK_STEPS
    assert all(np.isfinite(v).all() for v in cols.values())


def test_links_accept_nullable_arrow_endpoints():
    pa = pytest.importorskip("pyarrow")
    spec, _blob = (
        xy.links_chart(
            xy.links(
                pa.array([0.0, None, 1.0]),
                [0.0, 1.0, 2.0],
                pa.array([1.0, 2.0, None]),
                [1.0, 2.0, 3.0],
            )
        )
        .figure()
        .build_payload()
    )
    assert _trace(spec, "links")["n_marks"] == LINK_STEPS  # one finite row


def test_dodge_density_warning_names_dodge(monkeypatch):
    import xy.marks as marks_module  # noqa: PLC0415

    monkeypatch.setattr(marks_module, "DIRECT_SOFT_CEILING", 3)
    with pytest.warns(RuntimeWarning, match="dodge='y'"):
        xy.scatter_chart(xy.scatter(np.arange(5.0), ["a"] * 5, dodge="y")).figure()


@pytest.mark.parametrize(
    ("chart", "message"),
    [
        (
            lambda: xy.scatter_chart(xy.scatter([0.0, 1.0], [0.0, 1.0], dodge="y")),
            "categorical y axis",
        ),
        (lambda: xy.polar_chart(xy.scatter(["a", "a", "b"], [0, 0, 1], dodge="x")), "cartesian"),
        (lambda: xy.scatter_chart(xy.scatter([0.0], ["a"], dodge="z")), "dodge must be"),
        (lambda: xy.scatter_chart(xy.scatter([0.0], ["a"], dodge="y", density=True)), "density"),
        (
            lambda: xy.scatter_chart(xy.scatter([0.0], ["a"], dodge="y", dodge_spread=0.0)),
            "dodge_spread",
        ),
    ],
)
def test_dodge_validation(chart, message):
    with pytest.raises(ValueError, match=message):
        chart().figure().build_payload()


def test_dodged_scatter_refuses_streaming_append():
    fig = _timeline(dodge="y").figure()
    fig.build_payload()
    with pytest.raises(ValueError, match="dodged"):
        fig.append(0, np.array(["2025-02-01"], dtype="datetime64[D]"), np.array([0.0]))


def test_undodged_scatter_props_are_unchanged():
    # Reflex plan digests hash a mark's props: dodge must ride only when set.
    assert "dodge" not in xy.scatter([0.0], [0.0]).props
    assert xy.scatter([0.0], ["a"], dodge="y").props["dodge"] == "y"


def test_a_zero_offset_scatter_still_claims_its_link_endpoints_first():
    # The first dodged scatter's lone point needs no offset, but it matches
    # the endpoint first; a later scatter's coincident pair must not move it.
    fig = xy.scatter_chart(
        xy.scatter([0.0], ["a"], size=10, dodge="y"),
        xy.scatter([0.0, 0.0], ["a", "a"], size=10, dodge="y"),
        xy.links([5.0], ["a"], [0.0], ["a"]),
        width=600,
        height=200,
    ).figure()
    assert np.any(fig._dodge_layout(fig.traces[1], 600))
    spec, blob = fig.build_payload()
    cols = _payload_columns(spec, blob, _trace(spec, "links"))
    assert cols["y1"][LINK_STEPS - 1] == pytest.approx(fig.traces[0].y.values[0], abs=1e-6)


def test_dodge_clusters_a_later_large_marker_with_the_ones_it_reaches_back_over():
    # Run positions 0, 4, 8 px; the last disc (r=10) reaches back to -2 px,
    # covering both small ones (r=1). Sweeping by centre would end the first
    # cluster at 4 px and leave the third overlapping the first.
    out = _dodge.dodge_offsets(
        np.array([0.0, 4.0, 8.0]),
        np.zeros(3),
        np.array([2.0, 2.0, 20.0]),
        run_px_per_unit=1.0,
        lane_px_per_unit=100.0,
    )
    lane_px = out * 100.0
    # One cluster stacked in run order: touching gaps 1+1 and 1+10.
    assert np.diff(lane_px) == pytest.approx([2.0, 11.0])
    run_px = np.array([0.0, 4.0, 8.0])
    radius = np.array([1.0, 1.0, 10.0])
    for i in range(3):
        for j in range(i + 1, 3):
            gap = np.hypot(run_px[i] - run_px[j], lane_px[i] - lane_px[j])
            assert gap >= radius[i] + radius[j] - 1e-9


def test_full_band_dodge_stays_in_its_lane_after_f32_encoding():
    # 65 lanes put the encoding offset at lane 32, so lane 48's half-lane edge
    # sits where f32 resolves ~2e-6 lanes; a saturated full-band cluster there
    # must still decode (scatter and link endpoints) inside lane 48.
    lanes = [f"c{i}" for i in range(65)]
    n = 11
    fig = xy.scatter_chart(
        # Lanes take first-appearance order: declare all 65 first.
        xy.scatter([9.0] * 65, lanes, size=1),
        xy.scatter(
            [0.0] * n + [5.0, 5.0],
            ["c48"] * n + ["c0", "c64"],
            size=40,
            dodge="y",
            dodge_spread=1.0,
        ),
        xy.links([0.0, 0.0], ["c48", "c48"], [5.0, 5.0], ["c0", "c64"], curve="straight"),
        width=600,
        height=300,
    ).figure()
    spec, blob = fig.build_payload()
    scatter = [t for t in spec["traces"] if t["kind"] == "scatter"][1]
    ys = _column(blob, spec["columns"][scatter["y"]])
    assert np.ptp(ys[:n]) > 0.9  # saturated: the cluster fills the band

    # The client's category readout is `Math.round` (halves round up), not
    # numpy's round-half-to-even.
    def lane(values):
        return np.floor(np.asarray(values) + 0.5)

    assert np.all(lane(ys[:n]) == 48)
    links = _trace(spec, "links")
    cols = _payload_columns(spec, blob, links)
    # Straight links ship one segment per row; stride by what was emitted.
    steps = links["link"]["steps"]
    starts = cols["y0"][::steps]
    assert len(starts) == 2
    assert np.all(lane(starts) == 48)
