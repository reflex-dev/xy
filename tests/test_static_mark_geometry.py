"""Inspect actual native output for projected marks and stroke-only symbols."""

import xml.etree.ElementTree as ET
from io import BytesIO

import numpy as np
import pytest
from PIL import Image

import xy


def pixels(chart):
    return np.asarray(Image.open(BytesIO(chart.to_png(scale=1))).convert("RGB")).astype(int)


def marker(symbol, width, alpha=1, x=2):
    return xy.chart(
        xy.scatter(
            [x],
            [2],
            symbol=symbol,
            color="#ff0000",
            size=50,
            opacity=1,
            stroke="#0000ff",
            stroke_width=width,
            style={"stroke-opacity": alpha},
        ),
        xy.x_axis(domain=(0, 4)),
        xy.y_axis(domain=(0, 4)),
        width=500,
        height=400,
    )


@pytest.mark.parametrize("symbol", ["plus_line", "x_line", "horizontal_line", "vertical_line"])
@pytest.mark.parametrize("x", [2.0, 2.003])
def test_open_symbols_have_xml_and_nonzero_centered_strokes(symbol, x):
    def coverage(width):
        chart = marker(symbol, width, x=x)
        tree = ET.fromstring(chart.to_svg())
        assert any(
            p.get("fill") == "none" and p.get("stroke-width") == str(width)
            for p in tree.findall(".//{*}path")
        )
        rgb = pixels(chart)
        return int(np.count_nonzero(rgb[:, :, 2] - rgb[:, :, 0] > 20))

    assert 0 < coverage(1) < coverage(8)


def test_transparent_edge_does_not_inherit_face():
    transparent = pixels(marker("circle", 12, 0))
    faint = pixels(marker("circle", 12, 0.01))
    opaque = pixels(marker("circle", 12, 1))
    assert np.max(np.abs(transparent - faint)) <= 4
    assert np.max(np.abs(transparent - opaque)) > 200


@pytest.mark.parametrize(
    ("orientation", "value", "reverse", "tip"),
    [
        ("vertical", 2, False, [True, True, False, False]),
        ("vertical", 2, True, [False, False, True, True]),
        ("horizontal", 2, False, [False, True, False, True]),
        ("horizontal", -2, False, [True, False, True, False]),
        ("horizontal", -2, True, [False, True, False, True]),
    ],
)
def test_tip_rounds_at_projected_value(orientation, value, reverse, tip):
    chart = xy.chart(
        xy.bar(
            [0], [value], orientation=orientation, corner_radius=(28, 0), color="#ff0000", opacity=1
        ),
        xy.x_axis(domain=(-3, 3), reverse=reverse),
        xy.y_axis(domain=(-3, 3), reverse=reverse),
        width=500,
        height=400,
    )
    rgb = pixels(chart)
    y, x = np.where((rgb[:, :, 0] > 220) & (rgb[:, :, 1] < 55))
    lft, right, top, bottom = x.min() + 3, x.max() - 3, y.min() + 3, y.max() - 3
    green = rgb[[top, top, bottom, bottom], [lft, right, lft, right], 1]
    assert (green > 200).tolist() == tip
    root = ET.fromstring(chart.to_svg())
    assert any(p.get("d", "").count(" A ") == 2 for p in root.findall(".//{*}path"))


@pytest.mark.parametrize("axis", ["log", "symlog"])
def test_non_linear_export_uses_curve(axis):
    def line(curve):
        return xy.chart(xy.line([1, 2, 4, 8], [1, 9, 1, 4], curve=curve), xy.x_axis(type_=axis))

    linear, smooth = line("linear"), line("smooth")
    assert linear.to_svg() != smooth.to_svg()
    assert not np.array_equal(pixels(linear), pixels(smooth))


@pytest.mark.parametrize("axis", ["linear", "log", "symlog"])
def test_coincident_smooth_boundaries_enclose_no_area(axis):
    y = [1, 9, 1, 4]
    chart = xy.chart(
        xy.area([1, 2, 4, 8], y, base=y, color="red", opacity=1, curve="smooth", line_width=0),
        xy.x_axis(type_=axis),
        width=500,
        height=330,
    )
    rgb = pixels(chart)
    assert not np.any((rgb[:, :, 0] > 215) & (rgb[:, :, 1] < 40))
    path = next(
        p for p in ET.fromstring(chart.to_svg()).findall(".//{*}path") if p.get("fill") == "red"
    )
    assert path.get("d").count(" C ") == 6


@pytest.mark.parametrize("symbol", ["horizontal_line", "vertical_line", "plus_line", "x_line"])
def test_open_marker_strokes_keep_their_endpoints(symbol):
    chart = marker(symbol, 50)
    path = next(
        p
        for p in ET.fromstring(chart.to_svg()).findall(".//{*}path")
        if p.get("stroke-width") == "50"
    )
    assert path.get("stroke-linecap") == "square"
    rgb = pixels(chart)
    assert np.any(rgb[:, :, 2] - rgb[:, :, 0] > 200)
