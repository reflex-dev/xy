"""Contract probes at the public notebook API and message boundary.

Run explicitly under pytest. No notebook server, browser, or user data needed.
"""

from copy import deepcopy

import pytest

import xy
from xy.channel import ChannelCallbacks, handle_message


@pytest.fixture
def chart():
    c = xy.scatter_chart(xy.scatter([1, 2], [1, 2]), xy.scatter([3, 4], [3, 4]))
    yield c
    if c._widget is not None:
        c._widget.close()


@pytest.mark.parametrize("kind", ["select", "select_polygon"])
def test_state_is_a_snapshot(chart, kind):
    chart.widget()
    geometry = (
        dict(x0=0, x1=2, y0=0, y1=2) if kind == "select" else dict(points=[[0, 0], [4, 0], [0, 4]])
    )
    handle_message(chart.figure(), {"type": kind, **geometry})
    state = chart.view_state()
    before = deepcopy(state)
    if kind == "select":
        state["selection"]["range"]["x0"] = 99
    else:
        state["selection"]["polygon"][0][0] = 99
    assert chart.view_state() == before


def test_lasso_callback_cannot_change_committed_polygon(chart):
    def on_brush(brush):
        brush["polygon"][0][0] = 99

    points = [[0, 0], [4, 0], [0, 4]]
    chart.widget()
    msg, _ = handle_message(
        chart.figure(),
        dict(type="select_polygon", points=points, include_rows=True),
        callbacks=ChannelCallbacks(on_brush=on_brush),
    )
    assert (msg["polygon"], chart.view_state()["selection"]["polygon"]) == (points, points)


def test_selection_callback_cannot_change_reply_ids(chart):
    def on_select(selection):
        selection.per_trace[0][0] = 1

    msg, _ = handle_message(
        chart.figure(),
        dict(type="select", x0=0, x1=1, y0=0, y1=1, include_rows=True),
        callbacks=ChannelCallbacks(on_select=on_select),
    )
    assert msg["canonical_row_ids"][0]["ids"] == [0], msg


@pytest.mark.parametrize("bad_id", [-0.7, True])
def test_strict_trace_id_for_programmatic_rows(chart, bad_id):
    with pytest.raises(ValueError):
        chart.select(rows={bad_id: [0]})


def test_duplicate_trace_alias_never_double_counts(chart, monkeypatch):
    sent = []
    monkeypatch.setattr(chart.widget(), "send", lambda msg, **kw: sent.append(msg))
    with pytest.raises(ValueError):
        chart.select(rows={0: [0], "0": [0]})
    assert not sent


def test_closed_widget_can_be_reopened(chart):
    first = chart.widget()
    first.close()
    assert chart.show(display="widget").comm is not None


def test_failed_row_send_preserves_selection(chart, monkeypatch):
    def fail(*args, **kwargs):
        raise RuntimeError("simulated send failure")

    monkeypatch.setattr(chart.widget(), "send", fail)
    before = chart.view_state()
    with pytest.raises(RuntimeError, match="simulated send failure"):
        chart.select(rows=[0])
    assert chart.view_state() == before


@pytest.mark.parametrize("host", ["chart", "widget"])
def test_append_supplies_required_opacity(host):
    c = xy.scatter_chart(xy.scatter([1, 2], [3, 4], opacity=[0.2, 0.3]))
    target = c if host == "chart" else c.widget()
    try:
        with pytest.raises(ValueError, match="pass opacity="):
            target.append(0, [3], [5])
        target.append(0, [3], [5], opacity=[0.4])
        assert len(c.select_range(0, 5, 0, 6)) == 3
    finally:
        if c._widget is not None:
            c._widget.close()


def test_chart_append_forwards_only_supplied_tails(chart, monkeypatch):
    calls = []
    monkeypatch.setattr(chart.widget(), "append", lambda *args, **kw: calls.append(kw))
    chart.append(0, [3], [5])
    chart.append(0, [4], [6], color=["blue"], stroke_width=[0])
    assert calls == [{}, {"color": ["blue"], "stroke_width": [0]}]


@pytest.mark.parametrize("mode", ["x", "y"])
def test_axis_brush_mode_round_trip(chart, mode):
    box = dict(x0=0, x1=2, y0=0, y1=2, mode=mode)
    figure = chart.figure()
    assert figure._validated_state_selection(range=box) == {"range": box}
    handle_message(figure, {"type": "select", **box})
    assert chart.view_state()["selection"] == {"range": box}
    assert handle_message(figure, {"type": "select", **dict(box, mode="oops")}) is None
    assert chart.view_state()["selection"] == {"range": box}


def test_polygon_budget_matches_kernel_before_send(chart, monkeypatch):
    sent = []
    monkeypatch.setattr(chart.widget(), "send", sent.append)
    chart.select(polygon=[[1, 2]] * 2048)
    with pytest.raises(ValueError, match="2048"):
        chart.select(polygon=[[1, 2]] * 2049)
    assert len(sent) == 1


@pytest.mark.parametrize("category", [None, 0])
def test_delayed_pointer_events_ignore_hidden_rows(category):
    fig = xy.chart(xy.scatter([0, 1, 2], [float("nan"), 1, 2], color=["A", "A", "B"])).figure()
    fig.build_payload()
    seen = []
    callbacks = ChannelCallbacks(on_hover=seen.append, on_click=seen.append)
    fig.legend_toggle(0, True, category)
    for kind in ["pick", "click"]:
        handle_message(fig, dict(type=kind, trace=0, index=0), callbacks=callbacks)
    assert seen == []
    fig.legend_toggle(0, False, category)
    handle_message(fig, dict(type="click", trace=0, index=0), callbacks=callbacks)
    assert [row["index"] for row in seen] == [1]


@pytest.mark.parametrize(
    ("axis", "x", "y", "points"),
    [
        (xy.x_axis(type_="log"), 10, 30, [[1, 0], [100, 0], [100, 100]]),
        (xy.y_axis(type_="symlog"), 30, 9, [[0, 0], [0, 99], [100, 99]]),
    ],
)
def test_lasso_casts_in_display_coordinates_and_returns_source_ids(axis, x, y, points):
    fig = xy.chart(xy.scatter([200, x, 200], [200, y, 0]), axis).figure()
    reply, _ = handle_message(fig, dict(type="select_polygon", points=points, include_rows=True))
    assert reply["canonical_row_ids"][0]["ids"] == [1]
    assert reply["polygon"] == points
