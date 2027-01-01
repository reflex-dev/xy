"""Actual pixels, hover and CSV coordinates must agree on every grid."""

from __future__ import annotations

import base64
import io
import os
import xml.etree.ElementTree as ET

import numpy as np
import pytest
from PIL import Image

import xy
from conftest import probe_document, run_browser_probe
from xy.export import find_chromium

RGB = np.array([[[255, 0, 0], [0, 255, 0]], [[0, 0, 255], [255, 255, 0]]], dtype=np.uint8)


def _pixels(chart, fmt, mode="RGB"):
    if fmt == "svg":
        elem = ET.fromstring(chart.to_svg()).find(".//{*}image")
        data = base64.b64decode(elem.get("href").split(",")[1])
    else:
        data = chart.to_png(scale=1)
    return np.asarray(Image.open(io.BytesIO(data)).convert(mode))


@pytest.mark.parametrize("readonly", [False, True])
def test_heatmap_preserves_input(readonly):
    z = RGB.astype(float)
    z.flags.writeable = not readonly
    xy.chart(xy.heatmap(z)).to_svg()
    np.testing.assert_array_equal(z, RGB)


def test_byte_alpha_and_mixed_float_alpha():
    rgba = np.array([[[255, 0, 0, 128], [0, 0, 255, 1]]], dtype=np.uint8)
    trace = xy.chart(xy.heatmap(rgba)).figure().traces[0]
    np.testing.assert_allclose(trace.rgba_grid[-1].values, np.array([128, 1]) / 255)
    floating = rgba.astype(float)
    floating[..., 3] = [0.5, 1]
    trace = xy.chart(xy.heatmap(floating)).figure().traces[0]
    np.testing.assert_allclose(trace.rgba_grid[-1].values, [0.5, 1])


@pytest.mark.parametrize(("rx", "ry"), [(False, False), (True, False), (False, True), (True, True)])
@pytest.mark.parametrize("fmt", ["png", "svg"])
def test_heatmap_quadrants(rx, ry, fmt):
    chart = xy.heatmap_chart(
        xy.heatmap(RGB, opacity=1),
        xy.x_axis(reverse=rx, domain=(-0.5, 1.5)),
        xy.y_axis(reverse=ry, domain=(-0.5, 1.5)),
        width=500,
        height=400,
    )
    image = _pixels(chart, fmt)
    actual = (
        image
        if fmt == "svg"
        else image[[115, 115, 273, 273], [150, 385, 150, 385]].reshape(2, 2, 3)
    )
    expected = RGB if ry else RGB[::-1]
    np.testing.assert_array_equal(actual, expected[:, ::-1] if rx else expected)


@pytest.mark.parametrize("fmt", ["png", "svg"])
@pytest.mark.parametrize("color", ["#ff0000", ["#ff0000"] * 1000])
def test_density_quadrants(fmt, color):
    rng = np.random.default_rng(201)
    chart = xy.chart(
        xy.scatter(rng.normal(1, 0.08, 1000), rng.normal(8, 0.08, 1000), density=True, color=color),
        xy.x_axis(reverse=True, domain=(0, 10)),
        xy.y_axis(reverse=True, domain=(0, 10)),
    )
    image = _pixels(chart, fmt, "RGBA").astype(int)
    rows, cols = np.where((image[:, :, 0] - image[:, :, 1] > 50) & (image[:, :, 3] > 0))
    h, w, _ = image.shape
    assert len(rows) and cols.mean() > w / 2 and rows.mean() > h / 2


def _irregular():
    return xy.heatmap_chart(
        xy.heatmap([[0, 1, 0]], x=[0, 1, 100], opacity=1, colormap=["black", "red"]),
        xy.x_axis(domain=(-0.5, 149.5), reverse=True),
        width=500,
        height=400,
    )


@pytest.mark.parametrize("fmt", ["png", "svg"])
def test_cells_use_midpoint_edges(fmt):
    image = _pixels(_irregular(), fmt)
    row = image[len(image) // 2, :, 0]
    assert row[int(len(row) * 0.8)] > 200 and row[int(len(row) * 0.5)] < 50


def test_browser_pixels_hover_and_csv_share_irregular_grid(tmp_path):
    chromium = find_chromium()
    if not chromium:
        if os.environ.get("XY_REQUIRE_BROWSER"):
            pytest.fail("Chromium required")
        pytest.skip("Chromium unavailable")
    script = """
    <script>
      try {
        const view = window.__fcProbeView;
        view._drawNow();
        const gl = view.gl;
        const red = [0.5, 0.8].map(fraction => {
          const pixel = new Uint8Array(4);
          gl.readPixels(Math.floor(gl.drawingBufferWidth * fraction),
            Math.floor(gl.drawingBufferHeight / 2), 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, pixel);
          return pixel[0];
        });
        const hit = view._heatmapHover(view.gpuTraces[0], 12, 0);
        const csv = view._exportCsvText();
        document.body.setAttribute("data-xy-grid", JSON.stringify({red, index: hit.index, csv}));
      } catch(e) {
        document.body.setAttribute("data-xy-grid-error", String(e));
      }
    </script>"""
    result = run_browser_probe(
        chromium,
        probe_document(_irregular(), script),
        tmp_path / "grid.html",
        "data-xy-grid",
        label="heatmap coordinates",
    )
    assert result["index"] == 1
    assert result["red"][0] < 50 and result["red"][1] > 200
    assert [float(line.split(",")[4]) for line in result["csv"].splitlines()[1:]] == [0, 1, 100]


def test_imshow_default_origin_keeps_first_row_at_top():
    from xy import pyplot as plt

    fig, ax = plt.subplots()
    try:
        ax.imshow(RGB, interpolation="nearest")
        image = _pixels(ax._build_chart(640, 480), "svg")
        np.testing.assert_array_equal(image[0, 0], RGB[0, 0])
        np.testing.assert_array_equal(image[-1, 0], RGB[1, 0])
    finally:
        plt.close(fig)


def test_integer_imshow_clips_channels_before_normalizing_once():
    from xy import pyplot as plt

    fig, ax = plt.subplots()
    try:
        ax.imshow(np.array([[[300, 128, 0], [-20, 128, 255]]]), interpolation="nearest")
        image = _pixels(ax._build_chart(416, 248), "svg")
        np.testing.assert_array_equal(image[0], [[255, 128, 0], [0, 128, 255]])
    finally:
        plt.close(fig)


def test_browser_heatmap_cells_at_epoch_offsets(tmp_path):
    chromium = find_chromium()
    if not chromium:
        if os.environ.get("XY_REQUIRE_BROWSER"):
            pytest.fail("Chromium required")
        pytest.skip("Chromium unavailable")
    x = 1_700_000_000
    y = x * 1000
    chart = xy.heatmap_chart(
        xy.heatmap(
            [[0, 1, 0], [1, 1, 1], [0, 1, 0]],
            x=[x, x + 1, x + 4],
            y=[y, y + 1, y + 4],
            opacity=1,
            colormap=["black", "red"],
        ),
        xy.x_axis(domain=(x - 0.5, x + 5.5)),
        xy.y_axis(domain=(y - 0.5, y + 5.5), reverse=True),
        width=500,
        height=400,
    )
    script = """
    <script>
      const view = window.__fcProbeView;
      view._drawNow();
      const gl = view.gl;
      function red(x, y) {
        const pixel = new Uint8Array(4);
        gl.readPixels(Math.floor(gl.drawingBufferWidth*x), Math.floor(gl.drawingBufferHeight*y),
                      1, 1, gl.RGBA, gl.UNSIGNED_BYTE, pixel);
        return pixel[0];
      }
      const hit = view._heatmapHover(view.gpuTraces[0], 1700000001, 1700000000001);
      const cells = [0.05, 0.25, 0.4, 0.75];
      document.body.setAttribute("data-grid", JSON.stringify({
        index: hit.index, x: cells.map(v => red(v, 0.95)), y: cells.map(v => red(0.05, 1-v))
      }));
    </script>"""
    result = run_browser_probe(
        chromium,
        probe_document(chart, script),
        tmp_path / "epoch.html",
        "data-grid",
        label="epoch heatmap",
    )
    assert result["index"] == 4
    assert result["x"] == result["y"] == [0, 255, 255, 0]


def test_latest_imshow_origin_sets_autoscaled_orientation():
    from xy import pyplot as plt

    fig, ax = plt.subplots()
    try:
        lower_layer = ax.imshow(RGB, origin="upper", interpolation="nearest")
        ax.imshow(RGB, origin="lower", interpolation="nearest")
        stream = io.BytesIO()
        fig.savefig(stream, format="png")
        image = Image.open(stream).convert("RGB")
        assert image.getpixel((image.width // 3, image.height // 3)) == (0, 0, 255)
        assert ax.get_ylim() == pytest.approx((-0.5, 1.5))
        lower_layer.set_data(RGB.copy())
        assert ax.get_ylim() == pytest.approx((-0.5, 1.5))
        ax.set_ylim(0, 3)
        ax.imshow(RGB, origin="upper", interpolation="nearest")
        assert ax.get_ylim() == (0, 3)
    finally:
        plt.close(fig)
