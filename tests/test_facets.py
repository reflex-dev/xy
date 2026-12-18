from __future__ import annotations

import html as _html
import re
import struct

import numpy as np
import pytest

import xy
from xy.facets import _facet_values, _subset_data


def _table() -> dict[str, list]:
    return {
        "x": [1.0, 2.0, 3.0, 1.0, 2.0, 3.0],
        "y": [1.0, 2.0, 3.0, 3.0, 2.0, 1.0],
        "g": ["a", "a", "a", "b", "b", "b"],
    }


def _png_size(png: bytes) -> tuple[int, int]:
    assert png[12:16] == b"IHDR"
    w, h = struct.unpack(">II", png[16:24])
    return int(w), int(h)


# -- shared domains preserve axis options (set_axis wipe regression) --------


def test_shared_domain_preserves_axis_options() -> None:
    grid = xy.facet_chart(
        xy.line(x="x", y="y"),
        xy.y_axis(type_="log", label="volts", format=".2f", tick_count=4),
        by="g",
        data=_table(),
    ).figure()
    domains = set()
    for fig in grid.figures:
        spec, _ = fig.build_payload()
        ya = spec["y_axis"]
        assert ya.get("scale") == "log"
        assert ya["label"] == "volts"
        assert ya.get("format") == ".2f"
        assert ya.get("tick_count") == 4
        domains.add(tuple(ya["domain"]))
    assert len(domains) == 1


def test_reversed_shared_axis_builds_and_stays_reversed() -> None:
    grid = xy.facet_chart(
        xy.line(x="x", y="y"),
        xy.x_axis(reverse=True),
        by="g",
        data=_table(),
    ).figure()
    ranges = set()
    for fig in grid.figures:
        spec, _ = fig.build_payload()
        assert spec["x_axis"].get("reverse") is True
        lo, hi = spec["x_axis"]["domain"]
        assert lo < hi  # stored domain is increasing; reverse is a render flag
        ranges.add(fig.x_range())
    assert len(ranges) == 1
    hi, lo = grid.figures[0].x_range()  # reversed axes report descending pairs
    assert hi > lo


# -- mark-level data subsetting ---------------------------------------------


def test_mark_level_data_is_subset_per_panel() -> None:
    mark_data = {
        "mx": [0.0, 1.0, 2.0, 0.0, 1.0, 2.0],
        "my": [5.0, 6.0, 7.0, 8.0, 9.0, 10.0],
    }
    grid = xy.facet_chart(
        xy.line(x="mx", y="my", data=mark_data),
        by="g",
        data={"g": _table()["g"]},
    ).figure()
    assert [fig.traces[0].n_points for fig in grid.figures] == [3, 3]
    assert grid.figures[0].traces[0].y.values.tolist() == [5.0, 6.0, 7.0]
    assert grid.figures[1].traces[0].y.values.tolist() == [8.0, 9.0, 10.0]


def test_raw_array_channels_raise_instead_of_duplicating() -> None:
    with pytest.raises(ValueError, match="pass column names"):
        xy.facet_chart(
            xy.line(x=np.arange(6.0), y=np.arange(6.0)),
            by="g",
            data={"g": _table()["g"]},
        ).figure()
    with pytest.raises(ValueError, match="pass column names"):
        xy.facet_chart(
            xy.scatter(x="x", y="y", color=np.arange(6.0)),
            by="g",
            data=_table(),
        ).figure()


def test_short_config_arrays_pass_through() -> None:
    # A 2-element dash pattern must not be confused with row data (n != 2).
    grid = xy.facet_chart(
        xy.line(x="x", y="y", dash=[4, 2]),
        by="g",
        data=_table(),
    ).figure()
    assert len(grid.figures) == 2


# -- facet split semantics ---------------------------------------------------


def test_facet_values_first_seen_order_and_codes() -> None:
    codes, labels = _facet_values({"g": ["b", "a", "b", "c", "a"]}, "g")
    assert labels == ["b", "a", "c"]
    assert codes.tolist() == [0, 1, 0, 2, 1]


def test_facet_values_object_column_fallback() -> None:
    codes, labels = _facet_values({"g": np.array(["b", None, 1, "b"], dtype=object)}, "g")
    assert labels == ["b", "(missing)", "1"]
    assert codes.tolist() == [0, 1, 2, 0]


def test_facet_values_numeric_column_merges_nans() -> None:
    codes, labels = _facet_values({"g": np.array([1.0, np.nan, 2.0, np.nan])}, "g")
    assert labels == ["1.0", "(missing)", "2.0"]
    assert codes.tolist() == [0, 1, 2, 1]


def test_facet_split_matches_row_membership() -> None:
    grid = xy.facet_chart(xy.line(x="x", y="y"), by="g", data=_table()).figure()
    assert grid.labels == ("a", "b")
    assert grid.figures[0].traces[0].y.values.tolist() == [1.0, 2.0, 3.0]
    assert grid.figures[1].traces[0].y.values.tolist() == [3.0, 2.0, 1.0]


# -- _subset_data contract ----------------------------------------------------


def test_subset_data_masks_only_row_aligned_columns() -> None:
    mask = np.array([True, False, True])
    out = _subset_data(
        {"a": [1.0, 2.0, 3.0], "scalar": 5, "config": [1, 2], "text": "hi"},
        mask,
        3,
    )
    assert out["a"].tolist() == [1.0, 3.0]
    assert out["scalar"] == 5
    assert out["config"] == [1, 2]
    assert out["text"] == "hi"


def test_subset_data_rejects_row_aligned_matrices() -> None:
    mask = np.array([True, False, True])
    z = np.zeros((3, 4))
    with pytest.raises(ValueError, match="multi-dimensional"):
        _subset_data({"z": z}, mask, 3)
    # A matrix whose first axis is not row-aligned passes through whole.
    out = _subset_data({"z": np.zeros((2, 4))}, mask, 3)
    assert out["z"].shape == (2, 4)


def test_subset_data_rejects_ragged_columns() -> None:
    mask = np.array([True, False, True])
    with pytest.raises(ValueError, match="ragged"):
        _subset_data({"a": [[1, 2], [3], [4, 5]]}, mask, 3)


# -- composed SVG -------------------------------------------------------------


def test_facet_svg_ids_are_unique_and_refs_resolve() -> None:
    grid = xy.facet_chart(
        xy.area(x="x", y="y", fill="linear-gradient(#fff, #000)"),
        by="g",
        data=_table(),
    ).figure()
    svg = grid.to_svg()
    ids = re.findall(r'id="([^"]+)"', svg)
    assert len(ids) == len(set(ids))
    refs = re.findall(r"url\(#([^)]+)\)", svg)
    assert refs and set(refs) <= set(ids)


def test_facet_labels_and_grid_title_render_once() -> None:
    grid = xy.facet_chart(xy.line(x="x", y="y"), by="g", data=_table(), title="My grid").figure()
    svg = grid.to_svg()
    assert svg.count(">My grid<") == 1
    assert svg.count(">a<") == 1
    assert svg.count(">b<") == 1
    html = grid.to_html()
    # rendered once as the grid heading (the head <title> is document metadata)
    assert html.count('xy-facet-title">My grid<') == 1
    assert html.count("My grid") == 2
    # panel titles are the facet labels, not "grid · label" composites
    assert [fig.title for fig in grid.figures] == ["a", "b"]


def test_facet_notebook_repr_isolates_standalone_document() -> None:
    chart = xy.facet_chart(
        xy.line(x="x", y="y"),
        by="g",
        data=_table(),
        cols=1,
        width=600,
        height=200,
        gap=10,
        title="Notebook facets",
    )

    repr_html = chart._repr_html_()
    document = _html.unescape(repr_html)

    assert repr_html.startswith('<iframe class="xy-notebook-frame"')
    assert 'sandbox="allow-scripts"' in repr_html
    assert 'width="600" height="434"' in repr_html
    assert "<!doctype html>" in document
    assert '<body class="xy-facet-document">' in document
    assert "html,body{" not in document
    assert ".xy-facet-document .xy-facet-grid{" in document


def test_facet_ipython_display_uses_isolated_repr(monkeypatch: pytest.MonkeyPatch) -> None:
    import IPython.display

    displayed: list[tuple[object, bool]] = []

    def record(value: object, *, raw: bool = False) -> None:
        displayed.append((value, raw))

    monkeypatch.setattr(IPython.display, "display", record)
    chart = xy.facet_chart(xy.line(x="x", y="y"), by="g", data=_table())

    chart._ipython_display_()

    assert len(displayed) == 1
    payload, raw = displayed[0]
    assert raw is True
    assert isinstance(payload, dict)
    assert payload["text/html"].startswith('<iframe class="xy-notebook-frame"')


# -- PNG geometry -------------------------------------------------------------


def test_facet_png_dimensions_and_default_scale() -> None:
    chart = xy.facet_chart(
        xy.line(x="x", y="y"),
        by="g",
        data=_table(),
        cols=2,
        width=600,
        height=200,
        gap=10,
    )
    grid = chart.figure()
    png = grid.to_png()  # default scale must match Figure.to_png (2.0)
    assert _png_size(png) == (1200, 2 * grid.grid_height)
    png1 = grid.to_png(scale=1.0)
    assert _png_size(png1) == (600, grid.grid_height)
    assert grid.grid_height == 200  # one row: no gaps, no title strip


def test_facet_chart_png_forwards_current_export_options() -> None:
    chart = xy.facet_chart(
        xy.line(x="x", y="y"),
        by="g",
        data=_table(),
        width=320,
        height=180,
    )

    assert chart.to_png(scale=1.0, gl="software").startswith(b"\x89PNG")


# -- shared categorical axes --------------------------------------------------


def test_shared_categorical_axis_uses_union_category_order() -> None:
    data = {
        "x": ["a", "b", "a", "c"],
        "y": [1.0, 2.0, 3.0, 4.0],
        "g": ["g1", "g1", "g2", "g2"],
    }
    grid = xy.facet_chart(xy.bar(x="x", y="y"), by="g", data=data).figure()
    specs = [fig.build_payload()[0] for fig in grid.figures]
    assert [spec["x_axis"]["categories"] for spec in specs] == [
        ["a", "b", "c"],
        ["a", "b", "c"],
    ]
    assert specs[0]["x_axis"]["domain"] == specs[1]["x_axis"]["domain"]


def test_shared_named_categorical_axis_uses_its_own_union_category_order() -> None:
    data = {
        "x": [1.0, 2.0, 3.0, 4.0],
        "category": ["a", "b", "a", "c"],
        "y": [1.0, 2.0, 3.0, 4.0],
        "g": ["g1", "g1", "g2", "g2"],
    }
    grid = xy.facet_chart(
        xy.line(x="x", y="y"),
        xy.line(x="category", y="y", x_axis="x2"),
        xy.x_axis(id="x2", side="top"),
        by="g",
        data=data,
    ).figure()
    specs = [fig.build_payload()[0] for fig in grid.figures]

    assert all("categories" not in spec["axes"]["x"] for spec in specs)
    assert [spec["axes"]["x2"]["categories"] for spec in specs] == [
        ["a", "b", "c"],
        ["a", "b", "c"],
    ]
    assert specs[0]["axes"]["x2"]["domain"] == specs[1]["axes"]["x2"]["domain"]


# -- interaction linking ------------------------------------------------------


def test_shared_axes_stay_independent_by_default() -> None:
    grid = xy.facet_chart(xy.line(x="x", y="y"), by="g", data=_table()).figure()
    assert all("link_group" not in fig.interaction for fig in grid.figures)


@pytest.mark.parametrize(
    ("link", "axes"),
    [("x", ["x"]), ("y", ["y"]), ("both", ["x", "y"]), (True, ["x", "y"])],
)
def test_link_is_explicit_and_selectable(link: str | bool, axes: list[str]) -> None:
    grid = xy.facet_chart(
        xy.line(x="x", y="y"), by="g", data=_table(), link=link, link_select=True
    ).figure()
    assert len({fig.interaction["link_group"] for fig in grid.figures}) == 1
    assert all(fig.interaction["link_axes"] == axes for fig in grid.figures)
    assert all(fig.interaction["link_select"] is True for fig in grid.figures)


def test_link_false_disables_runtime_axis_linking() -> None:
    grid = xy.facet_chart(xy.line(x="x", y="y"), by="g", data=_table(), link=False).figure()
    assert all("link_group" not in fig.interaction for fig in grid.figures)


def test_link_implies_initial_domain_sharing() -> None:
    grid = xy.facet_chart(
        xy.line(x="x", y="y"), by="g", data=_table(), share_x=False, link="x"
    ).figure()
    assert len({fig.x_range() for fig in grid.figures}) == 1


def test_invalid_link_rejected() -> None:
    with pytest.raises(ValueError, match="link must"):
        xy.facet_chart(xy.line(x="x", y="y"), by="g", data=_table(), link="z")


def test_user_link_group_is_not_overridden() -> None:
    grid = xy.facet_chart(xy.line(x="x", y="y"), by="g", data=_table(), link_group="mine").figure()
    assert all(fig.interaction["link_group"] == "mine" for fig in grid.figures)


# -- misc ---------------------------------------------------------------------


def test_facet_chart_requires_by_eagerly() -> None:
    with pytest.raises(TypeError, match="by="):
        xy.facet_chart(xy.line(x="x", y="y"), data=_table())


def test_stairs_tooltip_channels_are_not_mislabeled() -> None:
    chart = xy.stairs_chart(
        xy.stairs(values="v", edges="e", data={"v": [1.0, 2.0], "e": [0.0, 1.0, 2.0]}),
        xy.tooltip(),
    )
    tooltip = chart.figure().tooltip
    assert tooltip is not None
    # values are heights (y) sampled at edge positions (x), not the reverse
    assert tooltip["aliases"] == {"v": "y", "e": "x"}
    assert tooltip["sources"]["v"] == [{"trace": 0, "channel": "y"}]
    assert tooltip["sources"]["e"] == [{"trace": 0, "channel": "x"}]


@pytest.mark.parametrize("on_mark", [True, False])
def test_panel_membership_and_identity_follow_sequence_columns(on_mark):
    rows = {"x": range(4), "y": range(10, 14), "id": list("abcd"), "group": list("abab")}
    grid = xy.facet_chart(
        xy.scatter(
            "x", "y", key="id", animation=False, event_fields=["id"], data=rows if on_mark else None
        ),
        xy.animation(match="key"),
        data=None if on_mark else rows,
        by=rows["group"],
    ).figure()
    for index, panel in enumerate(grid.figures):
        assert panel.traces[0].x.values.tolist() == [index, index + 2]
        assert panel.traces[0].animation["enabled"] is False
        row = panel.pick(0, 1)
        assert row["key"] == row["fields"]["id"] == rows["id"][index + 2]


def test_panel_widget_dispatches_once_to_the_right_facet():
    pytest.importorskip("anywidget")
    clicks, selections, brushes, views, starts = [], [], [], [], []
    grid = xy.facet_chart(
        xy.scatter("x", "y", key="id", animation=xy.animation(on_start=starts.append)),
        by="g",
        data={**_table(), "id": list("abcdef")},
        on_click=clicks.append,
        on_brush=brushes.append,
        on_select=selections.append,
        on_view_change=views.append,
    ).figure()
    widgets = grid.widget()
    try:
        panel = widgets[1]
        for msg in (
            dict(type="click", trace=0, index=1),
            dict(type="select", x0=1, x1=2, y0=1, y1=3),
            dict(type="view_change", x0=1, x1=2, y0=1, y1=3),
            dict(type="animation_start"),
        ):
            panel._on_custom_msg(panel, msg, [])
        assert [(e["facet"], e["key"]) for e in clicks] == [("b", "e")]
        assert [selection.facet for selection in selections] == ["b"]
        assert selections[0].index.tolist() == [0, 1]
        for events in (brushes, views, starts):
            assert [e["facet"] for e in events] == ["b"]
    finally:
        for widget in widgets:
            widget.close()


@pytest.mark.parametrize("link", [None, False])
def test_selection_only_facet_links_have_no_axis_policy(link):
    grid = xy.facet_chart(
        xy.scatter("x", "y"), by="g", data=_table(), link=link, link_select=True
    ).figure()
    policies = [fig.build_payload()[0]["interaction"] for fig in grid.figures]
    assert len({opts["link_group"] for opts in policies}) == 1
    assert all(opts["link_axes"] == [] and opts["link_select"] for opts in policies)


def test_mapping_facets_preserve_timezone_and_missing_dates() -> None:
    pd = pytest.importorskip("pandas")
    dates = pd.Series(
        pd.DatetimeIndex(
            ["2026-01-01", "2026-01-02", None, "2026-01-04"], tz="America/Los_Angeles"
        ),
        index=[11, 12, 13, 14],
    )
    chart = xy.facet_chart(
        xy.scatter("x", "y"),
        data=dict(x=dates, y=[1, 2, 3, 4], g=["A", "B", "A", "B"]),
        by="g",
    )
    first, second = chart.figure().figures
    assert first.build_payload()[0]["traces"][0]["n_marks"] == 1
    assert second.build_payload()[0]["traces"][0]["n_marks"] == 2
    utc = np.array(["2026-01-01T08", "2026-01-02T08", "2026-01-04T08"], dtype="datetime64[ms]")
    a, b, c = utc.astype(np.int64)
    np.testing.assert_equal(first.traces[0].x.values, [a, np.nan])
    np.testing.assert_equal(second.traces[0].x.values, [b, c])


def test_facet_timestamp_identity_retains_timezone_and_precision() -> None:
    pd = pytest.importorskip("pandas")
    ids = pd.Series(
        pd.date_range("2026-01-01", periods=4, freq="us", tz="America/Los_Angeles"),
        index=[11, 12, 13, 14],
    )
    grid = xy.facet_chart(
        xy.scatter("x", "y", key="id", event_fields=["id"]),
        data=dict(x=[1, 2, 3, 4], y=[1, 2, 3, 4], id=ids, g=["a", "b", "a", "b"]),
        by="g",
    ).figure()
    for i, panel in enumerate(grid.figures):
        for j in range(2):
            row = panel.pick(0, j)
            assert row["key"] == row["fields"]["id"] == ids.iloc[i + 2 * j].isoformat()
