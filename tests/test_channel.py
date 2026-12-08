"""The transport-agnostic dispatcher contract (reflex-integration §3.1).

`tests/test_widget.py` pins the anywidget wrapper path; this file pins
`channel.handle_message` directly — return values instead of captured sends —
so any future transport (the planned Reflex adapter routes) inherits a tested
contract. Deliberately never imports `xy.widget`.
"""

from __future__ import annotations

import numpy as np
import pytest

from xy._figure import DECIMATION_THRESHOLD, Figure, Selection
from xy.channel import ChannelCallbacks, handle_message


def handle(fig, content, **cbs):
    return handle_message(fig, content, None, callbacks=ChannelCallbacks(**cbs))


def test_malformed_view_messages_return_none():
    n = DECIMATION_THRESHOLD + 1
    fig = Figure().line(np.arange(n, dtype=np.float64), np.arange(n, dtype=np.float64))

    assert handle(fig, None) is None
    assert handle(fig, "view") is None
    assert handle(fig, {"type": "unknown-kind"}) is None
    assert handle(fig, {"type": "view", "x0": "left", "x1": 10.0}) is None
    assert handle(fig, {"type": "view", "x0": 0.0, "x1": 10.0, "px": "wide"}) is None
    assert handle(fig, {"type": "view", "x0": 0.0, "x1": 10.0, "px": True}) is None
    assert handle(fig, {"type": "view", "x0": 10.0, "x1": 0.0}) is None


def test_valid_view_returns_tier_update():
    n = DECIMATION_THRESHOLD + 1
    fig = Figure().line(np.arange(n, dtype=np.float64), np.arange(n, dtype=np.float64))

    reply = handle(fig, {"type": "view", "x0": 100.0, "x1": 5_000.0, "px": 640, "seq": 3})

    assert reply is not None
    msg, buffers = reply
    assert msg["type"] == "tier_update"
    assert msg["traces"][0]["x_range"] == [100.0, 5_000.0]
    assert msg["seq"] == 3
    assert msg["traces"]
    assert buffers


def test_malformed_density_pick_and_select_return_none_without_callbacks():
    fig = Figure().scatter(np.arange(10.0), np.arange(10.0))
    fired = []

    assert handle(fig, {"type": "density_view", "trace": "bad"}) is None
    assert handle(fig, {"type": "pick", "trace": "bad", "index": 0}) is None
    assert handle(fig, {"type": "pick", "trace": 0, "index": "bad"}) is None
    assert (
        handle(
            fig,
            {"type": "select", "x0": "left", "x1": 1.0, "y0": 0.0, "y1": 1.0},
            on_brush=fired.append,
            on_select=fired.append,
        )
        is None
    )
    assert fired == []


def test_valid_pick_replies_after_malformed_input_and_fires_hover():
    fig = Figure().scatter(np.arange(3.0), np.arange(3.0))
    hovered = []

    assert handle(fig, {"type": "pick", "trace": "bad", "index": 0}) is None
    reply = handle(fig, {"type": "pick", "trace": 0, "index": 1, "seq": 7}, on_hover=hovered.append)

    assert reply is not None
    msg, buffers = reply
    assert buffers is None  # pick_result ships without a buffers list
    assert msg["type"] == "pick_result"
    assert msg["seq"] == 7
    assert msg["row"]["index"] == 1
    assert msg["row"]["x"] == 1.0
    assert hovered == [msg["row"]]


def test_heatmap_pick_message_replies_without_raising():
    z = np.arange(20 * 20, dtype=float).reshape(20, 20)
    fig = Figure().heatmap(z).contour(z, levels=8)
    hovered = []

    reply = handle(
        fig,
        {"type": "pick", "seq": 7, "trace": 0, "index": 250},
        on_hover=hovered.append,
    )

    assert reply is not None
    msg, buffers = reply
    assert buffers is None
    assert msg["type"] == "pick_result"
    assert msg["seq"] == 7
    assert msg["row"]["color_value"] == z.reshape(-1)[250]
    assert hovered == [msg["row"]]


def test_stale_drill_seq_pick_replies_row_none_without_hover():
    fig = Figure().scatter(np.arange(3.0), np.arange(3.0))
    hovered = []

    reply = handle(
        fig,
        {"type": "pick", "trace": 0, "index": 1, "seq": 9, "drill_seq": 42},
        on_hover=hovered.append,
    )

    # The reply still ships (the client clears hover on the empty result),
    # but the Python callback must not fire for a dead coordinate space.
    assert reply is not None
    msg, buffers = reply
    assert msg == {"type": "pick_result", "seq": 9, "row": None}
    assert buffers is None
    assert hovered == []


def test_click_fires_callback_and_returns_none():
    fig = Figure().scatter(np.arange(3.0), np.arange(3.0))
    clicked = []

    assert handle(fig, {"type": "click", "trace": 0, "index": 2}, on_click=clicked.append) is None
    assert clicked and clicked[0]["index"] == 2
    # Malformed click: no callback, still None.
    assert (
        handle(fig, {"type": "click", "trace": "bad", "index": 2}, on_click=clicked.append) is None
    )
    assert len(clicked) == 1


def test_animation_lifecycle_callbacks_are_sanitized_and_replyless():
    fig = Figure().scatter(np.arange(3.0), np.arange(3.0))
    started = []
    ended = []

    assert (
        handle(
            fig,
            {"type": "animation_start", "phase": "enter", "ignored": object()},
            on_animation_start=started.append,
        )
        is None
    )
    assert (
        handle(
            fig,
            {"type": "animation_end", "phase": "update", "cancelled": True},
            on_animation_end=ended.append,
        )
        is None
    )

    assert started == [{"phase": "enter"}]
    assert ended == [{"phase": "update", "cancelled": True}]


def test_view_change_short_circuits_without_callback():
    fig = Figure().scatter(np.arange(3.0), np.arange(3.0))
    views = []

    # No callback: parsed or not, nothing happens.
    assert handle(fig, {"type": "view_change", "x0": "bad"}) is None
    assert handle(fig, {"type": "view_change", "x0": 0.0, "x1": 1.0, "y0": 0.0, "y1": 1.0}) is None
    # Callback present: parsed floats + source.
    reply = handle(
        fig,
        {"type": "view_change", "x0": 0, "x1": 2, "y0": 0, "y1": 3, "source": "wheel"},
        on_view_change=views.append,
    )
    assert reply is None
    assert views == [
        {
            "ranges": {"x": [0.0, 2.0], "y": [0.0, 3.0]},
            "source": "wheel",
            "axes": [],
            "phase": "end",
            "interaction_id": None,
            "x0": 0.0,
            "x1": 2.0,
            "y0": 0.0,
            "y1": 3.0,
        }
    ]
    # Malformed with callback: dropped.
    assert handle(fig, {"type": "view_change", "x0": "bad"}, on_view_change=views.append) is None
    assert (
        handle(
            fig,
            {"type": "view_change", "x0": np.nan, "x1": 2.0, "y0": 0.0, "y1": 3.0},
            on_view_change=views.append,
        )
        is None
    )
    assert (
        handle(
            fig,
            {"type": "view_change", "x0": 2.0, "x1": 0.0, "y0": 3.0, "y1": 0.0},
            on_view_change=views.append,
        )
        is None
    )
    assert len(views) == 2
    assert views[-1] == {
        "ranges": {"x": [0.0, 2.0], "y": [0.0, 3.0]},
        "source": "view",
        "axes": [],
        "phase": "end",
        "interaction_id": None,
        "x0": 0.0,
        "x1": 2.0,
        "y0": 0.0,
        "y1": 3.0,
    }


def test_view_change_accepts_range_map_and_semantic_metadata():
    fig = Figure().scatter(np.arange(3.0), np.arange(3.0))
    fig.set_axis("y2")
    views = []

    assert (
        handle(
            fig,
            {
                "type": "view_change",
                "ranges": {"x": [0, 2], "y": [0, 3], "y2": [95, 105]},
                "source": "wheel_zoom",
                "axes": ["x", "y2"],
                "phase": "end",
                "interaction_id": 42,
            },
            on_view_change=views.append,
        )
        is None
    )
    assert views == [
        {
            "ranges": {"x": [0.0, 2.0], "y": [0.0, 3.0], "y2": [95.0, 105.0]},
            "source": "wheel_zoom",
            "axes": ["x", "y2"],
            "phase": "end",
            "interaction_id": 42,
            "x0": 0.0,
            "x1": 2.0,
            "y0": 0.0,
            "y1": 3.0,
        }
    ]


def test_select_fires_brush_before_select_and_returns_selection_reply():
    fig = Figure().scatter(np.arange(10.0), np.arange(10.0))
    order = []
    brush_calls = []
    select_calls = []

    reply = handle(
        fig,
        {
            "type": "select",
            "x0": 5.0,
            "x1": 2.0,
            "y0": 0.0,
            "y1": 6.0,
            "seq": "selection:7",
        },
        on_brush=lambda r: (order.append("brush"), brush_calls.append(r)),
        on_select=lambda s: (order.append("select"), select_calls.append(s)),
    )

    assert order == ["brush", "select"]
    assert brush_calls == [{"x0": 2.0, "x1": 5.0, "y0": 0.0, "y1": 6.0}]  # normalized
    np.testing.assert_array_equal(select_calls[0].index, [2, 3, 4, 5])
    assert reply is not None
    msg, buffers = reply
    assert msg["type"] == "selection"
    assert msg["seq"] == "selection:7"
    assert msg["total"] == 4
    assert buffers is not None and len(buffers) == len(msg["traces"])


def test_lasso_select_returns_only_points_inside_polygon():
    fig = Figure().scatter(
        np.array([0.0, 1.0, 2.0, 1.0, 4.0]),
        np.array([0.0, 0.5, 0.0, 2.0, 4.0]),
    )
    brush_calls = []
    select_calls = []
    polygon = [[-0.5, -0.5], [2.5, -0.5], [1.0, 1.5]]

    reply = handle(
        fig,
        {"type": "select_polygon", "points": polygon},
        on_brush=brush_calls.append,
        on_select=select_calls.append,
    )

    assert brush_calls == [{"polygon": polygon}]
    np.testing.assert_array_equal(select_calls[0].index, [0, 1, 2])
    assert reply is not None
    msg, buffers = reply
    assert msg["type"] == "selection" and msg["total"] == 3
    np.testing.assert_array_equal(np.frombuffer(buffers[0], dtype=np.uint32), [0, 1, 2])


@pytest.mark.parametrize(
    "points",
    [None, [], [[0, 0], [1, 1]], [[0, 0], [1, 0], [float("nan"), 1]], [[0, 0, 2]]],
)
def test_malformed_lasso_selection_is_dropped(points):
    fig = Figure().scatter(np.arange(3.0), np.arange(3.0))
    assert handle(fig, {"type": "select_polygon", "points": points}) is None


def test_select_wire_mask_is_shipped_space_selection_is_canonical():
    x = np.array([0.0, np.nan, 2.0, 3.0, 4.0])
    y = np.array([0.0, 1.0, 2.0, np.nan, 4.0])
    fig = Figure().scatter(x, y)
    select_calls = []

    reply = handle(
        fig,
        {"type": "select", "x0": 1.5, "x1": 4.5, "y0": 1.5, "y1": 4.5},
        on_select=select_calls.append,
    )

    assert reply is not None
    msg, buffers = reply
    # Canonical rows 2 and 4 are selected (rows 1 and 3 carry NaN).
    np.testing.assert_array_equal(select_calls[0].index, [2, 4])
    # The wire mask speaks shipped-vertex positions: NaN rows were dropped at
    # ship time, so canonical rows [0, 2, 4] became shipped [0, 1, 2].
    wire = np.frombuffer(buffers[0], dtype=np.uint32)
    np.testing.assert_array_equal(wire, [1, 2])
    assert msg["traces"][0]["count"] == 2


def test_select_clear_returns_empty_selection_and_fires_callback():
    fig = Figure().scatter(np.arange(3.0), np.arange(3.0))
    select_calls = []

    reply = handle(fig, {"type": "select_clear"}, on_select=select_calls.append)

    assert reply == ({"type": "selection", "traces": [], "total": 0}, None)
    assert len(select_calls) == 1
    assert isinstance(select_calls[0], Selection)
    assert len(select_calls[0]) == 0


def test_select_clear_echoes_request_identity():
    fig = Figure().scatter(np.arange(3.0), np.arange(3.0))

    reply = handle(fig, {"type": "select_clear", "seq": "selection:9"})

    assert reply == (
        {"type": "selection", "traces": [], "total": 0, "seq": "selection:9"},
        None,
    )


def test_buffers_argument_is_accepted_and_ignored():
    fig = Figure().scatter(np.arange(3.0), np.arange(3.0))

    reply = handle_message(fig, {"type": "pick", "trace": 0, "index": 0}, [b"ignored"])

    assert reply is not None
    assert reply[0]["row"]["index"] == 0


def test_callback_exceptions_propagate():
    """'Never raises' covers client-supplied data, not user-callback bugs."""
    fig = Figure().scatter(np.arange(3.0), np.arange(3.0))

    def boom(_row):
        raise RuntimeError("user callback bug")

    with pytest.raises(RuntimeError, match="user callback bug"):
        handle(fig, {"type": "pick", "trace": 0, "index": 1}, on_hover=boom)


def test_coordinate_pick_uses_canonical_grid_and_axis_scale():
    fig = Figure().line([1, 10, 100], [9, 2, 5])
    fig.axis_options["x"] = {"type": "log"}
    row = handle(fig, {"type": "pick", "trace": 0, "index": 999, "along": "x", "value": 40})[0][
        "row"
    ]
    assert (row["index"], row["x"], row["y"]) == (2, 100, 5)
    row = handle(fig, {"type": "pick", "trace": 0, "index": 999, "along": "y", "value": 3.5})[0][
        "row"
    ]
    assert (row["index"], row["x"], row["y"]) == (1, 10, 2)


def test_coordinate_pick_skips_gaps_and_rejects_invalid_queries():
    fig = Figure().line([0, 1, 2, 3], [10, np.nan, 12, 13])
    query = {"type": "pick", "trace": 0, "index": 0, "along": "x", "value": 1}
    assert handle(fig, query)[0]["row"]["index"] == 0
    # 10**400 is an int no float holds: None, not an OverflowError escaping.
    for value in [None, True, "1", float("nan"), float("inf"), 10**400]:
        assert handle(fig, {**query, "value": value})[0]["row"] is None
    assert handle(fig, {**query, "along": "z"})[0]["row"] is None
    fig.traces[0].hidden = True
    assert handle(fig, query)[0]["row"] is None
    duplicates = Figure().line([0, 0, 2], [10, 11, 12])
    assert handle(duplicates, query)[0]["row"]["index"] == 0
    scatter = Figure().scatter([0, 1], [10, 11])
    assert handle(scatter, query)[0]["row"] is None


def test_coordinate_pick_rejects_overflow_without_raising():
    fig = Figure().line([0, 1], [10, 11])
    assert (
        handle(fig, {"type": "pick", "trace": 0, "index": 0, "along": "x", "value": 10**1000})[0][
            "row"
        ]
        is None
    )


def test_coordinate_pick_crosses_million_row_nan_gap():
    n = 1_000_000
    y = np.full(n, np.nan)
    y[0], y[-1] = 10, 20
    fig = Figure().line(np.arange(n, dtype=float), y)
    for value, expected in [(400_000, 0), (600_000, n - 1)]:
        row = handle(fig, {"type": "pick", "trace": 0, "index": 1, "along": "x", "value": value})[
            0
        ]["row"]
        assert row["index"] == expected


def test_coordinate_pick_crosses_long_gaps_like_a_row_by_row_walk():
    """The neighbour search scans in bounded vectorized blocks; it must land on
    exactly the rows a one-row-at-a-time walk would, across long NaN runs, the
    column ends and runs of equal x."""
    rng = np.random.default_rng(7)
    n = 5_000
    x = np.sort(rng.integers(0, 2_000, n).astype(float))
    y = rng.normal(size=n)
    y[100:3_100] = np.nan  # a 3,000-row gap inside a vectorized block
    y[:5] = np.nan
    y[-5:] = np.nan
    fig = Figure().line(x, y)

    def walked(value):
        valid = np.isfinite(x) & np.isfinite(y)
        right = int(np.searchsorted(x, value))
        left = right - 1
        while left >= 0 and not valid[left]:
            left -= 1
        while right < n and not valid[right]:
            right += 1
        cands = [i for i in (left, right) if 0 <= i < n]
        idx = min(cands, key=lambda i: (abs(x[i] - value), i))
        first = int(np.searchsorted(x, x[idx]))
        while first < idx and not valid[first]:
            first += 1
        return first

    for value in [-5.0, 0.0, 30.5, 400.0, 900.25, 1_250.0, 1_999.0, 2_500.0]:
        row = handle(fig, {"type": "pick", "trace": 0, "index": 0, "along": "x", "value": value})
        assert row[0]["row"]["index"] == walked(value), value


def test_silent_band_pick_answers_without_firing_on_hover():
    """A band picks every row it lists; only its primary pick reaches
    `on_hover`, so a three-line chart does not fire it three times per x."""
    fig = Figure().line([0.0, 1.0, 2.0], [3.0, 4.0, 5.0])
    fired = []
    loud = handle(fig, {"type": "pick", "seq": 7, "trace": 0, "index": 1}, on_hover=fired.append)
    quiet = handle(
        fig,
        {"type": "pick", "seq": 8, "trace": 0, "index": 2, "silent": True},
        on_hover=fired.append,
    )
    assert loud[0]["row"]["y"] == 4.0 and quiet[0]["row"]["y"] == 5.0
    assert [row["index"] for row in fired] == [1]
    # The reply repeats the flag, and only then: the Reflex wrapper raises
    # `on_point_hover` from replies, so it has to tell the two apart.
    assert loud[0] == {"type": "pick_result", "seq": 7, "row": loud[0]["row"]}
    assert quiet[0] == {"type": "pick_result", "seq": 8, "row": quiet[0]["row"], "silent": True}
    # Only a literal `true` is silent, as for the request.
    truthy = handle(fig, {"type": "pick", "seq": 9, "trace": 0, "index": 1, "silent": 1})
    assert "silent" not in truthy[0]
