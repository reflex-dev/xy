"""Density membership and aggregation must agree across tiers and storage backends."""

import os

import numpy as np
import pytest

import xy
from xy import _density, _payload, interaction, kernels


def _view(fig, window):
    msg, parts = fig.density_view(0, *window, 512, 384)
    entry = msg["traces"][0]
    density = entry["density"]
    shape = density["h"], density["w"]
    assert entry["mode"] == entry["tier"] == "density"
    grid = np.frombuffer(parts[density["buf"]], np.uint8).reshape(shape)
    rgba = None
    if "rgba" in density:
        rgba = np.frombuffer(parts[density["rgba"]], np.uint8).reshape(*shape, 4)
    return entry, grid, rgba


@pytest.mark.parametrize("colored", [False, True])
@pytest.mark.parametrize("transpose", [False, True])
def test_unequal_zoom_keeps_thin_stripes(monkeypatch, colored, transpose):
    monkeypatch.setattr(interaction, "PYRAMID_MIN_POINTS", 100)
    monkeypatch.setattr(interaction, "SCATTER_DENSITY_THRESHOLD", 100)
    monkeypatch.setattr(interaction, "PYRAMID_BASE_DIM", 256)
    x = np.full(40002, 0.25)
    y = (np.arange(len(x)) % 8) / 8 + 0.0001
    x[:2] = y[:2] = [0, 1]
    xr, yr = (0.225, 0.275), (0, 1)
    if transpose:
        x, y, xr, yr = y, x, yr, xr
    style = dict(color=np.linspace(0, 1, len(x))) if colored else {}
    fig = xy.chart(xy.scatter(x, y, density=True, **style)).figure()
    entry, grid, rgba = _view(fig, (*xr, *yr))
    assert entry["visible"] == len(x) - 2
    assert entry["binning"] == "pyramid-L0"
    assert np.count_nonzero(grid.any(axis=0 if transpose else 1)) >= 8
    if colored:
        np.testing.assert_equal(rgba[:, :, 3] > 0, grid > 0)


@pytest.mark.parametrize("origin", [0.0, 1.7e9, -1.7e9])
def test_pyramid_includes_both_limits_after_translation(monkeypatch, origin):
    monkeypatch.setattr(interaction, "PYRAMID_MIN_POINTS", 100)
    monkeypatch.setattr(interaction, "SCATTER_DENSITY_THRESHOLD", 100)
    monkeypatch.setattr(interaction, "PYRAMID_BASE_DIM", 256)
    x = np.repeat([origin, origin + 1], 25000)
    y = np.repeat([0.0, 1.0], 25000)
    fig = xy.chart(xy.scatter(x, y, density=True)).figure()
    entry, grid, _ = _view(fig, (origin, origin + 1, 0, 1))
    assert entry["binning"].startswith("pyramid")
    assert entry["visible"] == len(x)
    assert grid[0, 0] == grid[-1, -1] == 255


@pytest.mark.parametrize("scale", ["linear", "log", "symlog"])
@pytest.mark.parametrize("clipped", [False, True])
def test_closed_chart_edges_exclude_the_next_float(monkeypatch, scale, clipped):
    monkeypatch.setattr(interaction, "SCATTER_DENSITY_THRESHOLD", 10)
    values = np.repeat([1.0, 100.0], 50)
    if clipped:
        values = np.r_[values, np.nextafter(100.0, np.inf), np.nextafter(1.0, 0)]
    before = values.copy()
    fig = xy.chart(
        xy.scatter(values, values, color=values.copy(), density=True),
        xy.x_axis(type_=scale, domain=(1, 100)),
        xy.y_axis(type_=scale, domain=(1, 100)),
    ).figure()
    spec, parts = fig.build_payload_split()
    entry = spec["traces"][0]
    d = entry["density"]
    grid = np.frombuffer(parts[spec["columns"][d["buf"]]["buf"]], np.uint8)
    alpha = np.frombuffer(parts[spec["columns"][d["rgba"]]["buf"]], np.uint8)[3::4]
    assert entry["visible"] == 100
    assert grid[0] == grid[-1] == alpha[0] == alpha[-1] == 255
    update, zoom, rgba = _view(fig, (1, 100, 1, 100))
    assert update["visible"] == 100
    assert zoom[0, 0] == zoom[-1, -1] == 255
    np.testing.assert_equal(rgba[:, :, 3] > 0, zoom > 0)
    np.testing.assert_array_equal(values, before)
    assert kernels.bin_2d(values, values, 1, 100, 1, 100, 8, 8).sum() == 50


@pytest.mark.parametrize("transpose", [True, False])
@pytest.mark.parametrize("color", ["continuous", "rgba", "categorical", None])
def test_chunked_mapped_density_matches_ram_including_color(
    tmp_path, monkeypatch, transpose, color
):
    monkeypatch.setattr(interaction, "SCATTER_DENSITY_THRESHOLD", 10)
    n = 6000
    rng = np.random.default_rng(42)
    disk = np.memmap(tmp_path / "points", np.float64, mode="w+", shape=(n,))
    disk[:] = np.resize([1.0, 10.0, 100.0], n)
    y = rng.random(n)
    colors = {
        "continuous": rng.random(n),
        "categorical": np.resize(["a", "b", "c"], n),
        "rgba": rng.random((n, 4)),
        None: None,
    }[color]
    window = (0, 1, 1, 100) if transpose else (1, 100, 0, 1)

    def make(data):
        xvals, yvals = (y, data) if transpose else (data, y)
        axis = xy.y_axis if transpose else xy.x_axis
        return xy.chart(
            xy.scatter(xvals, yvals, color=colors, density=True), axis(type_="log", domain=(1, 100))
        ).figure()

    ram = make(np.array(disk))
    expected = ram.build_payload()
    _, target, target_color = _view(ram, window)
    clipped = (0, 1, 10, 100) if transpose else (10, 100, 0, 1)
    _, crop, crop_color = _view(ram, clipped)
    monkeypatch.setattr(_density, "SCAN_ROWS", 701)
    mapped = make(disk)
    assert mapped.build_payload() == expected
    entry, grid, rgba = _view(mapped, window)
    assert entry["binning"] == "bin2d-oversized"
    assert entry["visible"] == n
    np.testing.assert_array_equal(grid, target)
    np.testing.assert_array_equal(rgba, target_color)
    update, grid, rgba = _view(mapped, clipped)
    assert update["visible"] == 2 * n // 3
    np.testing.assert_array_equal(grid, crop)
    np.testing.assert_array_equal(rgba, crop_color)


def test_oversized_first_paint_uses_the_visible_count_and_axis_space(monkeypatch):
    monkeypatch.setattr(_payload, "_U32_MAX", 5)
    monkeypatch.setattr(_density, "SCAN_ROWS", 3)
    f = xy.chart(
        xy.scatter([0, 1, 10, 100, 1000, 2000], np.ones(6), density=True),
        xy.x_axis(type_="log", domain=(1, 1000)),
    ).figure()
    spec, parts = f.build_payload_split()
    entry = spec["traces"][0]
    d = entry["density"]
    grid = np.frombuffer(parts[spec["columns"][d["buf"]]["buf"]], np.uint8).reshape(d["h"], d["w"])
    assert d["overlay_omitted"] == "rows_exceed_u32"
    assert entry["visible"] == 4
    np.testing.assert_equal(
        np.flatnonzero(grid.any(axis=0)), [0, d["w"] // 3, 2 * d["w"] // 3, d["w"] - 1]
    )


def test_finite_extreme_bypasses_an_unrepresentable_pyramid(monkeypatch):
    monkeypatch.setattr(interaction, "PYRAMID_MIN_POINTS", 2)
    monkeypatch.setattr(interaction, "SCATTER_DENSITY_THRESHOLD", 1)
    hi = np.finfo(float).max
    lo = np.nextafter(hi, 0)
    f = xy.chart(xy.scatter([lo, hi], [0.0, 1.0], density=True)).figure()
    entry, grid, _ = _view(f, (lo, hi, 0, 1))
    assert entry["visible"] == 2
    assert grid[0, 0] == grid[-1, -1] == 255


@pytest.mark.parametrize("scale,lo", [("log", 1.7e18), ("symlog", 1.7e18), ("symlog", -1.7e18)])
def test_narrow_nonlinear_window_keeps_distinct_clusters(monkeypatch, scale, lo):
    monkeypatch.setattr(interaction, "SCATTER_DENSITY_THRESHOLD", 10)
    monkeypatch.setattr(_density, "SCAN_ROWS", 77)
    hi = lo + 1024
    values = np.repeat([lo - 256, lo, lo + 512, hi, hi + 256], 100)
    fig = xy.chart(
        xy.scatter(values, np.ones_like(values), density=True),
        xy.x_axis(type_=scale, domain=(lo, hi)),
        xy.y_axis(domain=(0, 2)),
    ).figure()
    spec, parts = fig.build_payload_split()
    initial = spec["traces"][0]
    d = initial["density"]
    grid = np.frombuffer(parts[spec["columns"][d["buf"]]["buf"]], np.uint8).reshape(d["h"], d["w"])
    update, zoom, _ = _view(fig, (lo, hi, 0, 2))
    for entry, bins in [(initial, grid), (update, zoom)]:
        assert entry["visible"] == 300
        assert entry["density"]["max"] == 100
        first, middle, last = np.flatnonzero(bins.any(axis=0))
        assert first == 0 and last == bins.shape[1] - 1
        assert abs(middle - bins.shape[1] / 2) <= 1


@pytest.mark.parametrize(
    "scale,t,step", [("linear", 1.7e9, 1), ("log", 1.7e18, 256), ("symlog", -1.7e18, 256)]
)
def test_epoch_seconds_render_on_both_sides_of_the_grid(tmp_path, scale, t, step):
    from conftest import run_browser_probe
    from xy.export import find_chromium

    chromium = find_chromium()
    if chromium is None:
        if os.environ.get("XY_REQUIRE_BROWSER"):
            pytest.fail("XY_REQUIRE_BROWSER is set but no Chromium installation was found")
        pytest.skip("Chromium unavailable")
    chart = xy.chart(
        xy.scatter(np.repeat([t, t + step], 150000), np.linspace(0, 1, 300000), density=True),
        xy.x_axis(type_=scale, domain=(t - step, t + 2 * step)),
        xy.y_axis(domain=(0, 1)),
        width=600,
        height=300,
    )
    call = 'xy.renderStandalone(document.getElementById("chart"), spec, buf);'
    probe = """
      delete spec.traces[0].density.sample;
      const view = xy.renderStandalone(document.getElementById("chart"), spec, buf);
      view._drawNow();
      const gl = view.gl;
      const w = gl.drawingBufferWidth, h = gl.drawingBufferHeight;
      const pixels = new Uint8Array(w*h*4);
      gl.readPixels(0, 0, w, h, gl.RGBA, gl.UNSIGNED_BYTE, pixels);
      const samples = [0,0,0];
      for (let i = 0; i < w*h; i++) {
        if (pixels[4*i + 3] > 10) {
          const u = (i%w + 0.5) / w;
          samples[Math.abs(u - 1/3) < .02 ? 0 : Math.abs(u - 2/3) < .02 ? 1 : 2]++;
        }
      }
      let zoomOut = null;
      if (view.axes.x.scale === "symlog") {
        const g = view.gpuTraces[0];
        const start = g.density.xRange[0];
        view.view.ranges.x = [start, -start];
        view._drawDensity(g);
        const prog = view.densityProg;
        zoomOut = gl.getUniform(prog, gl.getUniformLocation(prog, "u_view"))[1];
      }
      document.body.dataset.epoch = JSON.stringify({samples, zoomOut});
    """
    result = run_browser_probe(
        chromium,
        chart.to_html().replace(call, probe),
        tmp_path / "epoch.html",
        "data-epoch",
        label="epoch density pixels",
    )
    left, right, elsewhere = result["samples"]
    assert left and right and not elsewhere
    if scale == "symlog":
        start = t - step
        span = -np.log1p(3 * step / (start - 1))
        assert result["zoomOut"] == pytest.approx(2 * np.log1p(-start) / span)
