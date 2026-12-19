"""Public pyplot operations must preserve unrelated figures, panels and artists."""

from __future__ import annotations

from io import BytesIO
from xml.etree import ElementTree

import numpy as np
import pytest

import xy.pyplot as plt


def _export(fig, fmt="svg") -> bytes:
    target = BytesIO()
    fig.savefig(target, format=fmt)
    return target.getvalue()


def test_close_respects_figure_identity_and_activation_order():
    old = plt.figure(7)
    plt.close(old)
    current = plt.figure(7)
    plt.close(old)
    assert plt.get_fignums() == [7]
    assert plt.gcf() is current

    first, ax = plt.subplots(num=1)
    second = plt.figure(2)
    plt.figure(3)
    plt.sca(ax)
    plt.figure(2)
    plt.close(second)
    plt.plot([11, 12])
    assert plt.gcf() is first
    assert len(ax.lines) == 1
    plt.close()
    assert plt.gcf().number == 3


@pytest.mark.parametrize("factory", [plt.figure, plt.subplots])
def test_invalid_layout_does_not_register_or_clear_a_figure(factory):
    fig = plt.figure(1)
    fig.gca().plot([1, 2])
    for num in (7, 7, 1):
        with pytest.raises(ValueError, match="layout"):
            factory(num=num, layout="typo", clear=True)
        assert plt.get_fignums() == [1]
        assert plt.gcf() is fig
        assert len(fig.gca().lines) == 1
    with pytest.raises(ValueError, match="layout"):
        plt.subplot_mosaic([["A"]], layout="typo")
    assert plt.get_fignums() == [1]


def test_numbered_subplots_can_clear_in_place():
    fig = plt.figure(7)
    old = fig.gca()
    old.plot([1, 2])
    twin = old.twinx()
    current, axes = plt.subplots(1, 2, num=7, clear=True)
    assert current is fig
    assert fig.axes == list(axes)
    assert not any(ax.lines for ax in axes)
    assert old.figure is twin.figure is None
    with pytest.raises(ValueError):
        plt.sca(old)


def test_current_image_tracks_selection_removal_and_clear():
    _, (left, right) = plt.subplots(1, 2)
    plt.sca(left)
    first = plt.imshow([[0, 1], [2, 3]])
    plt.sca(right)
    second = plt.imshow([[10, 11], [12, 13]])
    plt.sca(left)
    assert plt.gci() is first
    plt.clim(0, 2)
    assert first.norm(1) == pytest.approx(0.5)
    assert second.norm(11) == pytest.approx(1 / 3)
    with pytest.raises(ValueError, match="current Axes"):
        plt.sci(second)
    plt.cla()
    assert plt.gci() is second
    second.remove()
    assert plt.gci() is None
    plt.imshow([[1, 2], [3, 4]])
    left.remove()
    assert plt.gci() is None


def test_twin_artists_clear_and_remove_independently():
    fig, ax = plt.subplots()
    (primary,) = ax.plot([0, 1], [1, 2], color="#1369ab", label="primary")
    twin = ax.twinx()
    (secondary,) = twin.plot([0, 1], [101, 102], color="#ec12ab", label="secondary")
    assert ax.lines == ax.get_lines() == [primary]
    assert twin.lines == twin.get_lines() == [secondary]
    assert ax.get_legend_handles_labels()[1] == ["primary"]
    assert twin.get_legend_handles_labels()[1] == ["secondary"]
    assert b"ec12ab" in _export(fig)
    twin.set_ylim(50, 150)
    twin.clear()
    output = _export(fig)
    assert b"1369ab" in output and b"ec12ab" not in output
    assert not twin.lines and ax.lines == [primary]
    assert twin.get_ylim() == pytest.approx((0, 1))

    plt.sca(twin)
    plt.plot([0, 1], [15, 10], color="#ec12ab")
    twin.set_ylim(8, 16)
    ax.clear()
    output = _export(fig)
    assert b"1369ab" not in output and b"ec12ab" in output
    assert twin.get_ylim() == (8, 16)
    twin.remove()
    assert plt.gca() is ax
    assert twin.figure is None
    assert b"ec12ab" not in _export(fig)
    assert ax.twinx() is not twin


@pytest.mark.parametrize("axis", ["x", "y"])
@pytest.mark.parametrize("index", [0, 1])
def test_shared_limits_and_ticks_survive_removing_source_or_follower(axis, index):
    shape = (1, 3) if axis == "x" else (3, 1)
    fig, panels = plt.subplots(*shape, **{f"share{axis}": True})
    removed = panels[index]
    first, last = (ax for ax in panels if ax is not removed)
    setlim = f"set_{axis}lim"
    getlim = f"get_{axis}lim"
    getattr(removed, setlim)(3, 0)
    getattr(removed, f"set_{axis}ticks")([1, 2], ["One", "Two"])
    removed.remove()
    getattr(removed, setlim)(90, 110)
    assert getattr(first, getlim)() == (3, 0)
    group = getattr(first, f"get_shared_{axis}_axes")()
    assert group.joined(first, last)
    assert not group.joined(removed, first)
    assert b"One" in _export(fig)
    getattr(last, setlim)(4, 5)
    assert getattr(first, getlim)() == (4, 5)
    assert getattr(removed, getlim)() == (90, 110)


@pytest.mark.parametrize("scale", ["symlog", "asinh", "logit"])
def test_replacement_shared_source_keeps_the_scale_of_its_limits(scale):
    _, (removed, live) = plt.subplots(1, 2, sharex=True)
    removed.set_xscale(scale)
    removed.set_xlim(0.1, 0.9)
    removed.remove()
    assert live.get_xlim() == pytest.approx((0.1, 0.9))


def test_removed_explicitly_shared_axes_cannot_mutate_the_live_axis():
    fig = plt.figure()
    ax = fig.add_subplot(121)
    other = fig.add_subplot(122, sharex=ax)
    ax.set_xlim(1, 3)
    other.remove()
    other.set_xlim(5, 6)
    assert ax.get_xlim() == (1, 3)
    assert not ax.get_shared_x_axes().joined(ax, other)


def test_clear_discards_nested_insets_and_keeps_other_panels():
    fig, (parent, sibling) = plt.subplots(1, 2)
    inset = parent.inset_axes([0.1, 0.1, 0.6, 0.6])
    child = inset.inset_axes([0.1, 0.1, 0.6, 0.6])
    child.plot([1, 2], color="#fe1234")
    sibling.plot([2, 1], color="#1369ab")
    assert b"fe1234" in _export(fig)
    parent.clear()
    assert inset.figure is child.figure is None
    assert fig.axes == [parent, sibling]
    output = _export(fig)
    assert b"fe1234" not in output and b"1369ab" in output


@pytest.mark.parametrize("shape", [(1, 2), (2, 1)])
@pytest.mark.parametrize("removed", [0, 1])
def test_export_retains_the_surviving_grid_cell(shape, removed):
    fig, panels = plt.subplots(*shape)
    live = panels[1 - removed]
    live.plot([0, 1], [1, 2], color="#fe1234")
    bounds = live.get_position().bounds
    panels[removed].remove()
    assert b"fe1234" in _export(fig)
    assert _export(fig, "png").startswith(b"\x89PNG")
    assert _export(fig, "html")
    assert fig._measure_layout().rects == [bounds]


def test_shared_columns_do_not_shift_when_a_panel_is_removed():
    fig, axes = plt.subplots(2, 2, sharex="col")
    axes[0, 0].set_xlim(0, 3)
    axes[0, 1].set_xlim(10, 13)
    axes[0, 0].remove()
    assert [chart.figure().x_range() for chart in fig._charts()] == [(10, 13), (0, 3), (10, 13)]


@pytest.mark.parametrize("bad", [[[9], [8]], [1], 5, [[[1, 2]]], [[1, 2, 3]]])
def test_scatter_offsets_are_atomic_and_copied(bad):
    _, ax = plt.subplots()
    points = ax.scatter([1, 2], [3, 4])
    original = points.get_offsets().copy()
    with pytest.raises(ValueError, match="shape"):
        points.set_offsets(bad)
    np.testing.assert_array_equal(points.get_offsets(), original)
    pair = np.array([5.0, 6.0])
    points.set_offsets(pair)
    pair[:] = 0
    np.testing.assert_array_equal(points.get_offsets(), [[5, 6]])


@pytest.mark.parametrize("num", [7, "report"])
@pytest.mark.parametrize("shape", [(1, 1), (1, 2)])
def test_existing_figure_requires_clear_before_creating_numbered_subplots(num, shape):
    fig, old = plt.subplots(num=num)
    old.plot([1, 2])
    current = plt.figure(8)
    with pytest.raises(ValueError, match="clear=True"):
        plt.subplots(*shape, num=num)
    assert plt.gcf() is current
    assert fig.axes == [old] and len(old.lines) == 1
    reused, axes = plt.subplots(*shape, num=num, clear=True)
    assert reused is fig and old.figure is None
    assert fig.axes == list(np.atleast_1d(axes))
    assert not any(ax.lines for ax in fig.axes)


def test_figure_legend_collects_twin_labels_in_creation_order():
    fig, (left, right) = plt.subplots(1, 2)
    twin = left.twinx()
    left.plot([1, 2], label="Primary")
    twin.plot([20, 10], label="Secondary")
    right.plot([2, 3], label="Adjacent")
    legend = fig.legend()
    assert [item["name"] for item in legend.spec()["items"]] == ["Primary", "Adjacent", "Secondary"]
    assert b"Secondary" in _export(fig)
    twin.remove()
    assert [item["name"] for item in fig.legend().spec()["items"]] == ["Primary", "Adjacent"]


def test_twin_legends_are_owned_and_exported_independently():
    fig, host = plt.subplots()
    host.plot([1, 2], label="Primary")
    twin = host.twinx()
    twin.plot([20, 10], label="Secondary")
    secondary = twin.legend(loc="upper right")
    assert [item["name"] for item in secondary.spec()["items"]] == ["Secondary"]
    assert host.get_legend() is None
    svg = _export(fig)
    assert b"Secondary" in svg and b"Primary" not in svg
    primary = host.legend(loc="upper left")
    assert host.get_legend() is primary and twin.get_legend() is secondary
    svg = _export(fig)
    assert svg.count(b"Primary") == svg.count(b"Secondary") == 1
    twin.legend(["Revised"])
    assert host.get_legend_handles_labels()[1] == ["Primary"]
    assert twin.get_legend_handles_labels()[1] == ["Revised"]
    twin.clear()
    svg = _export(fig)
    assert b"Primary" in svg and b"Revised" not in svg


@pytest.mark.parametrize("style", ["o-", "s--"])
def test_twin_legends_keep_original_line_handles_and_markers(style):
    fig, host = plt.subplots()
    twin = host.twinx()
    for axis, name, color in ((host, "Primary", "#126aa2"), (twin, "Secondary", "#dd3851")):
        (line,) = axis.plot([3, 1, 2], style, label=name)
        line.set_markerfacecolor(color)
        handles, labels = axis.get_legend_handles_labels()
        assert handles == [line] and labels == [name]
        legend = axis.legend(loc="upper left" if axis is host else "upper right")
        marker = legend.spec()["items"][0]["style"]["legend_marker"]
        assert marker["symbol"] == ("circle" if style == "o-" else "square")
        assert marker["color"] == color
    svg = _export(fig)
    assert svg.count(b"#126aa2") == svg.count(b"#dd3851") == 4
    assert [item["style"]["legend_marker"]["color"] for item in fig.legend().spec()["items"]] == [
        "#126aa2",
        "#dd3851",
    ]


@pytest.mark.parametrize("explicit", [False, True])
def test_empty_host_legend_never_borrows_twin_labels(explicit):
    def make_figure(add_empty):
        fig, host = plt.subplots()
        twin = host.twinx()
        host.plot([1, 2])
        twin.plot([30, 20], label="Secondary")
        if add_empty:
            host.legend([], []) if explicit else host.legend()
        twin.legend(loc="upper right")
        return fig

    fig = make_figure(True)
    reference = make_figure(False)
    assert _export(fig).count(b"Secondary") == 1
    assert _export(fig, "png") == _export(reference, "png")
    assert fig._charts()[0].figure().build_payload()[0]["show_legend"] is False


def test_neighboring_scatter_is_not_a_line_marker():
    _, host = plt.subplots()
    twin = host.twinx()
    (line,) = host.plot([3, 1, 2], label="Plain")
    (other,) = twin.plot([2, 3, 1], "s", label="Squares")
    line.set_markerfacecolor("red")
    assert other.get_color() != "red"
    assert "legend_marker" not in host.legend().spec()["items"][0]["style"]


@pytest.mark.parametrize("side", ["host", "twin"])
def test_removing_a_marked_line_removes_its_marker_overlay(side):
    fig, host = plt.subplots()
    twin = host.twinx()
    axis = host if side == "host" else twin
    (line,) = axis.plot([3, 1, 2], "o-", color="#dd3851", label="Removed")
    assert b"#dd3851" in _export(fig)
    line.remove()
    assert b"#dd3851" not in _export(fig)


def test_triplot_marker_edits_and_removal_follow_the_line():
    fig, ax = plt.subplots()
    (line,) = ax.triplot(
        [0, 1, 2], [0, 2, 0], "o-", triangles=[[0, 1, 2]], color="#126aa2", label="Edges"
    )
    initial = _export(fig)
    line.set_markerfacecolor("#da3261")
    line.set_markeredgecolor("#342052")
    edited = _export(fig)
    assert b"#da3261" in edited and b"#342052" in edited and edited != initial
    line.set_markersize(14)
    assert _export(fig) != edited
    assert ax.get_legend_handles_labels()[1] == ["Edges"]
    line.remove()
    assert b"#da3261" not in _export(fig)


@pytest.mark.parametrize("axis", ["x", "y"])
@pytest.mark.parametrize(("target", "auto"), [(0, (1.15, 41.85)), (1, (-0.95, 41.95))])
def test_clear_shared_source_resets_group_then_autoscales_new_plots(axis, target, auto):
    fig, panels = plt.subplots(1, 3, **{f"share{axis}": True})
    for i, panel in enumerate(panels):
        values = [1 + 2 * i, 2 + 2 * i]
        panel.plot(values, values)
    source, middle, last = panels
    getattr(source, f"set_{axis}lim")(5, 10)

    def check(expected):
        for panel in panels:
            assert getattr(panel, f"get_{axis}lim")() == pytest.approx(expected)
        for chart in fig._charts():
            domain = chart.figure().axis_options[axis]["domain"]
            assert domain == pytest.approx(sorted(expected))

    check((5, 10))
    source.clear()
    assert not source.lines and middle.lines and last.lines
    check((0, 1))
    # Matplotlib retains the cleared panel's data limits for group autoscale
    # until the first new plot on that panel replaces them.
    panels[target].plot([20, 40], [20, 40])
    check(auto)
    getattr(last, f"set_{axis}lim")(20, 10)
    check((20, 10))
    source.plot([100, 200], [100, 200])
    check((20, 10))


@pytest.mark.parametrize(("axis", "share"), [("x", "col"), ("y", "row")])
def test_clearing_source_preserves_disjoint_groups_and_followers(axis, share):
    fig, grid = plt.subplots(2, 2, **{f"share{axis}": share})
    (source, sibling), others = grid.T if share == "col" else grid
    for panel in grid.flat:
        panel.plot([3, 4], [3, 4])
    setlim, getlim = f"set_{axis}lim", f"get_{axis}lim"
    getattr(sibling, setlim)(25, 5)
    getattr(others[1], setlim)(40, 50)
    fig._charts()
    source.cla()
    domains = [chart.figure().axis_options[axis]["domain"] for chart in fig._charts()]
    for panel, domain in zip(grid.flat, domains, strict=True):
        expected = (0, 1) if panel in (source, sibling) else (40, 50)
        assert domain == pytest.approx(expected)
        assert getattr(panel, getlim)() == pytest.approx(expected)
    getattr(source, setlim)(3, 8)
    sibling.clear()
    assert getattr(sibling, getlim)() == getattr(source, getlim)() == (3, 8)
    assert all(getattr(panel, getlim)() == (40, 50) for panel in others)


@pytest.mark.parametrize("axis", ["x", "y"])
def test_clear_explicitly_shared_source_keeps_panels_linked(axis):
    fig = plt.figure()
    source = fig.add_subplot(121)
    sibling = fig.add_subplot(122, **{f"share{axis}": source})
    sibling.plot([3, 4], [3, 4])
    getattr(source, f"set_{axis}lim")(5, 10)
    source.clear()
    assert getattr(sibling, f"get_{axis}lim")() == (0, 1)
    assert all(chart.figure().axis_options[axis]["domain"] == (0, 1) for chart in fig._charts())
    getattr(sibling, f"set_{axis}lim")(3, 1)
    assert getattr(source, f"get_{axis}lim")() == (3, 1)


def test_removing_cleared_shared_source_drops_its_previous_data_limits():
    fig, (source, first, last) = plt.subplots(1, 3, sharex=True)
    source.plot([1, 2], [0, 1])
    first.plot([3, 4], [0, 1])
    last.plot([5, 6], [0, 1])
    source.clear()
    source.remove()
    assert first.get_xlim() == last.get_xlim() == (0, 1)
    last.plot([20, 40], [0, 1])
    assert first.get_xlim() == last.get_xlim() == pytest.approx((1.15, 41.85))
    assert all(
        chart.figure().axis_options["x"]["domain"] == pytest.approx((1.15, 41.85))
        for chart in fig._charts()
    )


@pytest.mark.parametrize("axis", ["x", "y"])
def test_clear_after_shared_source_removal_preserves_group(axis):
    _, (old, first, last) = plt.subplots(1, 3, **{f"share{axis}": True})
    for panel in (old, first, last):
        panel.plot([1, 2], [1, 2])
    getattr(old, f"set_{axis}lim")(5, 10)
    old.remove()
    first.clear()
    assert not first.lines
    for panel in (first, last):
        assert getattr(panel, f"get_{axis}lim")() == (5, 10)
    getattr(last, f"set_{axis}lim")(3, 1)
    assert getattr(first, f"get_{axis}lim")() == (3, 1)


@pytest.mark.parametrize("num", [1, 3])
@pytest.mark.parametrize(
    "kwargs",
    [
        {"nrows": 0},
        {"ncols": 2, "width_ratios": [1]},
        {"sharex": "typo"},
        {"subplot_kw": {"projection": "typo"}},
    ],
)
def test_subplots_rejection_preserves_registry_and_contents(num, kwargs):
    existing, old = plt.subplots(num=1)
    old.plot([0, 1])
    active, current = plt.subplots(num=2)
    with pytest.raises(ValueError):
        plt.subplots(num=num, clear=True, **kwargs)
    assert plt.get_fignums() == [1, 2]
    assert plt.gcf() is active and plt.gca() is current
    assert existing.axes == [old] and old.figure is existing and len(old.lines) == 1
    assert existing.figure_tree.for_owner(old) is not None


@pytest.mark.parametrize(
    "styles",
    [
        {"c": ["r", "g", "b"]},
        {"s": [4, 9, 16]},
        {"alpha": [0.5, 0.6, 0.7]},
        {"edgecolors": ["b", "r", "g"], "linewidths": [1, 2, 3]},
        {"c": [0.1, 0.3, 0.8]},
    ],
)
def test_scatter_row_styles_survive_offset_edits(styles):
    fig, ax = plt.subplots()
    original = [[0, 0], [1, 1], [2, 2]]
    points = ax.scatter(*np.transpose(original), **styles)
    before = _export(fig, "png")
    points.set_offsets([0.5, 0.5])
    np.testing.assert_array_equal(points.get_offsets(), [[0.5, 0.5]])
    assert _export(fig, "png") != before
    if styles.get("c") == ["r", "g", "b"]:
        np.testing.assert_array_equal(points.get_facecolors(), [[1, 0, 0, 1]])
    points.set_offsets([*original, [3, 3]])
    if styles.get("c") == ["r", "g", "b"]:
        colors = points.get_facecolors()
        assert colors.shape == (4, 4)
        np.testing.assert_array_equal(colors[0], colors[3])
    assert _export(fig, "png") != before
    points.set_offsets(original)
    assert _export(fig, "png") == before


@pytest.mark.parametrize(
    ("areas", "diameters"),
    [
        ([4, 9, 16], [2, 3]),
        ([4, 9, 16], [2]),
        ([4, 4, 16], [2, 2]),
        ([9, 9, 9], [3, 3]),
        (9, [3, 3]),
        ([4, 9, 16], [2, 3, 4, 2]),
    ],
)
def test_scatter_offset_edits_keep_absolute_marker_sizes(areas, diameters):
    fig, ax = plt.subplots(dpi=72)
    points = ax.scatter([0, 1, 2], [0, 1, 2], s=areas, linewidths=0)

    def exported_diameters():
        svg = ElementTree.fromstring(_export(fig))
        return [2 * float(c.attrib["r"]) for c in svg.findall(".//{*}circle")]

    points.set_offsets([[i, i] for i in range(len(diameters))])
    assert exported_diameters() == pytest.approx(diameters)
    points.set_sizes([25, 36, 49])
    assert exported_diameters() == pytest.approx([5, 6, 7, 5][: len(diameters)])
    points.set_offsets([[0, 0], [1, 1], [2, 2]])
    assert exported_diameters() == pytest.approx([5, 6, 7])


@pytest.mark.parametrize("method", ["plot", "triplot"])
def test_marked_line_visibility_includes_overlay(method):
    image = pytest.importorskip("PIL.Image")
    fig, ax = plt.subplots()
    kw = {"triangles": [[0, 1, 2]]} if method == "triplot" else {}
    (line,) = getattr(ax, method)([0, 1, 2], [1, 2, 1], "-o", color="red", markersize=16, **kw)

    def red_pixels():
        pixels = np.asarray(image.open(BytesIO(_export(fig, "png"))).convert("RGB"))
        return np.all(pixels == [255, 0, 0], axis=2).sum()

    count = red_pixels()
    assert count > 0
    line.set_visible(False)
    assert red_pixels() == 0
    line.set_visible(True)
    assert red_pixels() == count
