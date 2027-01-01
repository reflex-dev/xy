"""Compare actual encoded paints and color guide geometry."""

from __future__ import annotations

import base64
import xml.etree.ElementTree as ET
from io import BytesIO

import numpy as np
import pytest
from PIL import Image, ImageColor

import xy


@pytest.mark.parametrize("split", [10, 50, 95])
def test_contour_guide_uses_painted_bands(split: int) -> None:
    chart = xy.chart(
        xy.contour(
            [[0, 100], [0, 100]],
            levels=[0, split, 100],
            filled=True,
            colormap=["#000000", "#ffffff"],
        ),
        xy.colorbar(),
    )
    svg = ET.fromstring(chart.to_svg())
    src = svg.find(".//{*}image").get("href")
    rgba = np.asarray(Image.open(BytesIO(base64.b64decode(src.split(",")[1]))))
    painted = np.unique(rgba[:, :, 0][rgba[:, :, 3] > 0]).tolist()
    bands = [r for r in svg.findall("./{*}rect") if r.get("fill", "").startswith("rgb(")]
    assert len(bands) == len(painted) == 2
    assert [ImageColor.getrgb(r.get("fill"))[0] for r in bands] == painted
    heights = [float(r.get("height")) for r in bands]
    assert heights[0] / sum(heights) == pytest.approx(split / 100, abs=0.005)


@pytest.mark.parametrize("color", ["#ff0000", ["#ff0000", "#00ff00"], [0, 1]])
@pytest.mark.parametrize("density", [False, True])
def test_scatter_swatch_uses_series_paint(color, density: bool) -> None:
    chart = xy.chart(
        xy.scatter([1, 2], [1, 2], color=color, name="A", density=density, colormap=["red", "red"]),
        xy.legend(),
    )
    assert chart.figure().build_payload()[0]["traces"][0]["legend_color"] == "#ff0000"
    svg = ET.fromstring(chart.to_svg())
    legend = next(
        g for g in svg.findall(".//{*}g") if any(n.text == "A" for n in g.findall("./{*}text"))
    )
    assert ImageColor.getrgb(legend.find("./{*}circle").get("fill")) == (255, 0, 0)


@pytest.mark.parametrize("kind", [xy.bar, xy.column])
def test_named_color_column_matches_direct_color_values(kind) -> None:
    table = dict(x=[1, 2, 3], y=[1, 2, 3], paint=np.eye(3))
    charts = [xy.chart(kind("x", "y", data=table, color=c)) for c in ("paint", table["paint"])]
    assert charts[0].figure().build_payload() == charts[1].figure().build_payload()
    assert charts[0].figure().build_payload()[0]["traces"][0]["color"]["mode"] == "direct_rgba"


@pytest.mark.parametrize("kind", [xy.bar, xy.column])
def test_style_supersedes_unused_color_column(kind):
    table = dict(x=[1, 2], y=[1, 2])
    mark = kind("x", "y", data=table, color="paint", style={"fill": "red"})
    red = kind("x", "y", data=table, color="red")
    assert xy.chart(mark).figure().build_payload() == xy.chart(red).figure().build_payload()


def test_corner_mask_triangle_retains_banded_guide():
    chart = xy.chart(
        xy.contour(
            [[0, 100, 0], [0, 100, np.nan]],
            levels=[0, 10, 100],
            filled=True,
            corner_mask=True,
            colormap=["#000000", "#ffffff"],
        ),
        xy.colorbar(ticks=[0, 10, 100]),
    )
    assert any(t.kind == "triangle_mesh" for t in chart.figure().traces)
    svg = ET.fromstring(chart.to_svg())
    bands = [r for r in svg.findall("./{*}rect") if r.get("fill", "").startswith("rgb(")]
    assert len(bands) == 2
    heights = [float(r.get("height")) for r in bands]
    assert heights[0] / sum(heights) == pytest.approx(0.1, abs=0.005)


@pytest.mark.parametrize("kind", [xy.bar, xy.column])
@pytest.mark.parametrize("paint", [None, [1, 2], np.tile([0.0, 1.0, 0.0], (2, 2, 1))])
def test_series_palette_takes_precedence_over_color_column(kind, paint):
    data = {"x": [1, 2], "y": [[2, 3], [4, 5]]}
    if paint is not None:
        data["paint"] = paint
    palette = ["red", "blue"]
    actual = xy.chart(kind("x", "y", data=data, color="paint", colors=palette))
    expected = xy.chart(kind("x", "y", data=data, colors=palette))
    assert actual.figure().build_payload() == expected.figure().build_payload()
