"""Axis labels, logarithmic visibility and colorbar precision across renderers."""

from __future__ import annotations

import json
import math
import os
import xml.etree.ElementTree as ET

import numpy as np
import pytest

import xy
from conftest import probe_document, run_browser_probe
from xy import _raster, _svg
from xy.config import DECIMATION_THRESHOLD
from xy.export import find_chromium


def _labels(chart):
    return [
        node.text
        for node in ET.fromstring(chart.to_svg()).findall(".//{*}text")
        if node.get("text-anchor") == "middle"
    ]


@pytest.mark.parametrize("origin", [-1.25, 0.25, 10.125, 1_000_000.25])
def test_explicit_tick_origin_round_trips(origin):
    ticks = [origin + i for i in range(3)]
    chart = xy.chart(xy.line(ticks, [1, 2, 1]), xy.x_axis(tick_values=ticks))
    assert list(map(float, _labels(chart))) == ticks


@pytest.mark.parametrize("origin, span", [(1, 1e-9), (1e8, 1e-5), (1e-6, 1e-12)])
def test_zoomed_ticks_remain_distinct(origin, span):
    domain = (origin, origin + span)
    chart = xy.chart(xy.line(domain, [0, 1]), xy.x_axis(domain=domain, tick_count=5))
    labels = list(map(float, _labels(chart)))
    assert len(labels) >= 2
    assert labels == sorted(set(labels))


@pytest.mark.parametrize("prefix", ["EUR ", "1 EUR ", "USD ", "$"])
def test_log_fallback_checks_numeric_core_before_currency(prefix):
    values = [0.001, 0.01, 0.1]
    chart = xy.chart(
        xy.line(values, [1, 2, 1]),
        xy.x_axis(type_="log", domain=(0.001, 0.1), format=prefix + ".0f"),
    )
    assert _labels(chart) == ["0.001", "0.01", "0.1"]
    assert _svg._fmt_axis({"scale": "log", "format": prefix + ".1f"}, 0.1, 1) == prefix + "0.1"


def test_calendar_and_power_ladders_stop_at_representable_bounds():
    dates = np.array(["9997-01-01", "9999-12-01"], dtype="datetime64[ms]")
    chart = xy.chart(xy.line(dates, [1, 2]), xy.x_axis(domain=tuple(dates.astype(float))))
    assert len(_labels(chart)) >= 2
    bounds = (1e307, 1.1e308)
    chart = xy.chart(xy.line(bounds, [1, 2]), xy.x_axis(type_="log", domain=bounds))
    assert list(map(float, _labels(chart))) == [1e307, 1e308]


@pytest.mark.parametrize("direction", [1, -1])
def test_area_sticks_only_to_zero_baseline(direction):
    values = np.array([1, 10, 100]) * direction
    for base in [0, np.zeros(3), direction * 0.5]:
        chart = xy.chart(xy.area([1, 2, 3], values, base=base), xy.y_axis(margin=0.05))
        lo, hi = sorted(np.array(chart.figure().y_range()) * direction)
        expected = float(np.min(base * direction))
        assert lo == pytest.approx(expected - 0.05 * (100 - expected) if expected else 0)
        assert hi == pytest.approx(100 + 0.05 * (100 - expected))


@pytest.mark.parametrize("mode", ["mask", "clip"])
@pytest.mark.parametrize("size", [3, DECIMATION_THRESHOLD + 1])
def test_log_area_keeps_clipped_base_for_initial_and_refined_views(mode, size):
    x = np.arange(size, dtype=float)
    chart = xy.chart(
        xy.area(x, 1 + x, base=0),
        xy.y_axis(type_="log", nonpositive=mode),
    )
    fig = chart.figure()
    scene = fig.build_payload()[0]["traces"][0]
    assert (scene["n_marks"] > 0) == (mode == "clip")
    if size > DECIMATION_THRESHOLD:
        view = fig.decimate_view(0, size // 2, 300)[0]["traces"][0]
        assert (view["base"]["len"] > 0) == (mode == "clip")
        assert view["base"]["len"] == view["x"]["len"] == view["y"]["len"]
    np.testing.assert_array_equal(fig.traces[0].base.values, np.zeros(size))


@pytest.mark.parametrize("mark", [xy.bar, xy.stem, xy.errorbar])
@pytest.mark.parametrize("mode", ["mask", "clip"])
def test_projected_rectangles_and_segments_are_finite(mark, mode):
    chart = xy.chart(
        mark([1, 2, 3], [1, 10, 100], **({"yerr": 1} if mark is xy.errorbar else {})),
        xy.y_axis(type_="log", domain=(0.1, 150), nonpositive=mode),
    )
    geometry = {"x", "y", "width", "height", "x1", "x2", "y1", "y2"}
    for node in ET.fromstring(chart.to_svg()).iter():
        for name in geometry.intersection(node.attrib):
            value = node.attrib[name]
            assert math.isfinite(float(value.removesuffix("%"))), (node.tag, name, value)
    assert chart.to_png(scale=1).startswith(b"\x89PNG")


def _colorbar_chart():
    return xy.chart(
        xy.scatter([0, 1], [0, 1], color=[1.0, 1.000001]),
        xy.colorbar(ticks=[1.0, 1.000001]),
    )


def test_distinct_colorbar_labels_in_svg_and_raster(monkeypatch):
    labels = []
    original = _raster._Cmd.text

    def record(self, x, y, anchor, size, color, s, **kwargs):
        labels.append(s)
        return original(self, x, y, anchor, size, color, s, **kwargs)

    monkeypatch.setattr(_raster._Cmd, "text", record)
    chart = _colorbar_chart()
    ticks = ET.fromstring(chart.to_svg()).findall("./{*}text")
    assert [tick.text for tick in ticks] == ["1", "1.000001"]
    chart.to_png(scale=1)
    assert "1.000001" in labels


def test_browser_and_native_formatter_parity(tmp_path):
    chromium = find_chromium()
    if not chromium:
        if os.environ.get("XY_REQUIRE_BROWSER"):
            pytest.fail("Chromium required")
        pytest.skip("Chromium unavailable")
    cases = [
        ({"format": spec}, value, 1)
        for spec in [".0f", ",.0f", ".1f", ".1%", "EUR ,.0f"]
        for value in [-1000.5, -2.5, -1.5, -0.5, 0.125, 0.25, 0.5, 1.5, 2.5, 1000.5]
    ]
    cases.extend(
        [
            ({"tick_values": [0.25, 1.25]}, 1.25, 1),
            ({"scale": "log", "format": "EUR .0f"}, 0.01, 1),
            ({}, 1.000000001, 1e-9),
            ({}, 1000000.125, 0.125),
        ]
    )
    script = """
    <script>
      try {
        const view = window.__fcProbeView;
        view._drawNow();
        const labels = CASES.map(args => view._axisTickText(...args));
        const ticks = Array.from(document.querySelectorAll('[data-xy-slot="colorbar_tick"]'));
        document.body.setAttribute("data-xy-precision", JSON.stringify({
          labels, colorbar: ticks.map(tick => tick.textContent)
        }));
      } catch (e) {
        document.body.setAttribute("data-xy-precision-error", String(e));
      }
    </script>""".replace("CASES", json.dumps(cases))
    result = run_browser_probe(
        chromium,
        probe_document(_colorbar_chart(), script),
        tmp_path / "precision.html",
        "data-xy-precision",
        label="axis and colorbar precision",
    )
    assert result["labels"] == [_svg._fmt_axis(*case) for case in cases]
    assert result["colorbar"] == ["1", "1.000001"]


def test_browser_log_area_tracks_the_sloping_top_edge(tmp_path):
    chromium = find_chromium()
    if not chromium:
        if os.environ.get("XY_REQUIRE_BROWSER"):
            pytest.fail("Chromium required")
        pytest.skip("Chromium unavailable")
    chart = xy.chart(
        xy.area([1, 2, 3], [1, 10, 100], color="#ff0000", opacity=1),
        xy.y_axis(type_="log", domain=(0.1, 150), nonpositive="clip"),
    )
    script = """
    <script>
      try {
        const view = window.__fcProbeView;
        view._drawNow();
        const gl = view.gl;
        const heights = [0.25, 0.75].map(fraction => {
          const x = Math.floor(fraction * gl.drawingBufferWidth);
          const height = gl.drawingBufferHeight;
          const pixels = new Uint8Array(4 * height);
          gl.readPixels(x, 0, 1, height, gl.RGBA, gl.UNSIGNED_BYTE, pixels);
          let red = 0;
          for (let i = 0; i < pixels.length; i += 4) {
            if (pixels[i] - pixels[i + 1] > 120) red++;
          }
          return red / height;
        });
        document.body.setAttribute("data-xy-log-area", JSON.stringify({heights}));
      } catch (e) {
        document.body.setAttribute("data-xy-log-area-error", String(e));
      }
    </script>"""
    result = run_browser_probe(
        chromium,
        probe_document(chart, script),
        tmp_path / "area.html",
        "data-xy-log-area",
        label="area baseline on log scales",
    )
    left, right = result["heights"]
    assert 0.3 < left < 0.6
    assert right > left + 0.2


def test_polar_multiple_locator_keeps_angular_labels():
    from xy import pyplot as plt

    fig, ax = plt.subplots(subplot_kw={"projection": "polar"})
    try:
        ax.plot(np.linspace(0, 2 * np.pi, 11), np.ones(11))
        ax.xaxis.set_major_locator(plt.MultipleLocator(np.pi / 2))
        svg = ET.fromstring(ax._build_chart(420, 320).to_svg())
        labels = [node.text for node in svg.findall(".//{*}text")]
        assert {"0", "π/2", "π", "3π/2"} <= set(labels)
        assert "2π" not in labels
    finally:
        plt.close(fig)


@pytest.mark.parametrize("kind", ["auto", "linear", "custom", "minor_only"])
def test_generated_ticks_have_readable_labels_without_moving_positions(kind):
    from xy import pyplot as plt

    class CustomLocator:
        def tick_values(self, lo, hi):
            return np.linspace(lo, hi, 6)

    fig, ax = plt.subplots()
    try:
        ax.plot([0, 1], [1, 2])
        ax.set_xlim(0, 1)
        if kind == "minor_only":
            ax.xaxis.set_minor_locator(plt.MultipleLocator(0.1))
        else:
            locator = {
                "auto": plt.AutoLocator(),
                "linear": plt.LinearLocator(6),
                "custom": CustomLocator(),
            }[kind]
            ax.xaxis.set_major_locator(locator)
        chart = ax._build_chart(640, 300)
        labels = _labels(chart)
        assert "0.6" in labels
        assert "0.6000000000000001" not in labels
        spec, _ = chart.figure().build_payload()
        axis = spec["axes"]["x"]
        assert axis["tick_labels"] == labels
        assert 0.6000000000000001 in axis["tick_values"]
    finally:
        plt.close(fig)


@pytest.mark.parametrize("kind", ["fixed", "offset", "linear"])
def test_positioned_locators_keep_fractional_origin(kind):
    from xy import pyplot as plt

    fig, ax = plt.subplots()
    try:
        ax.plot([0.125, 2.125], [1, 2])
        ax.set_xlim(0.125, 2.125)
        locator = {
            "fixed": plt.FixedLocator([0.125, 1.125, 2.125]),
            "offset": plt.MultipleLocator(1, offset=0.125),
            "linear": plt.LinearLocator(3),
        }[kind]
        ax.xaxis.set_major_locator(locator)
        assert _labels(ax._build_chart(640, 300)) == ["0.125", "1.125", "2.125"]
    finally:
        plt.close(fig)


@pytest.mark.parametrize(
    ("mark", "key"), [("bar", "x"), ("barh", "y"), ("plot", "x"), ("scatter", "x")]
)
def test_minor_locator_keeps_each_category_once(mark, key):
    from xy import pyplot as plt

    fig, ax = plt.subplots()
    try:
        names = ["Apples", "Oranges", "Berries"]
        getattr(ax, mark)(names, [2, 3, 1])
        ax.minorticks_on()
        chart = ax._build_chart(500, 290)
        labels = [n.text for n in ET.fromstring(chart.to_svg()).findall(".//{*}text")]
        assert all(labels.count(name) == 1 for name in names)
        axis = chart.figure().build_payload()[0]["axes"][key]
        assert axis["tick_values"] == [0.0, 1.0, 2.0]
        assert axis["categories"] == names
        assert not axis.get("tick_labels")
    finally:
        plt.close(fig)


def test_minor_locator_preserves_custom_category_labels():
    from xy import pyplot as plt

    fig, ax = plt.subplots()
    try:
        ax.bar(["Apples", "Oranges"], [2, 3])
        ax.set_xticks([0, 1], labels=["A", "O"])
        ax.minorticks_on()
        assert _labels(ax._build_chart(500, 290)) == ["A", "O"]
    finally:
        plt.close(fig)


@pytest.mark.parametrize("lo,hi", [(1, 1.000001), (1000000, 1000001), (0.1, 0.1000001)])
def test_automatic_colorbar_preserves_distinct_values(monkeypatch, lo, hi):
    labels = []
    original = _raster._Cmd.text

    def record(self, x, y, anchor, size, color, s, **kwargs):
        labels.append(s)
        return original(self, x, y, anchor, size, color, s, **kwargs)

    monkeypatch.setattr(_raster._Cmd, "text", record)
    chart = xy.chart(xy.scatter([0, 1], [0, 1], color=[lo, hi]), xy.colorbar())
    ticks = [t.text for t in ET.fromstring(chart.to_svg()).findall("./{*}text")]
    assert len(set(ticks)) == len(ticks) > 1
    chart.to_png(scale=1)
    assert all(value in labels for value in ticks)


@pytest.mark.parametrize(
    "start,end,expected",
    [
        ("0000", "0002", ["0000-01", "0000-07", "0001-01", "0001-07", "0002-01"]),
        ("0001", "0003", ["0001-01", "0001-07", "0002-01", "0002-07", "0003-01"]),
        ("0099", "0101", ["0099-01", "0099-07", "0100-01", "0100-07", "0101-01"]),
        ("275759", "275762", ["275759-01", "275760-01"]),
    ],
)
def test_client_calendar_keeps_utc_year_and_stops_at_date_limit(start, end, expected):
    import shutil
    import subprocess
    from pathlib import Path

    node = shutil.which("node")
    if not node:
        pytest.skip("Node unavailable")
    lo, hi = np.array([start, end], dtype="datetime64[ms]").astype(int).tolist()
    script = """
    import { timeTicks } from './js/src/30_ticks.ts';
    const {ticks} = timeTicks(...JSON.parse(process.argv[1]));
    console.log(JSON.stringify(ticks));
    """
    output = subprocess.check_output(
        [node, "--input-type=module", "-e", script, json.dumps([lo, hi])],
        cwd=Path(__file__).resolve().parents[1],
        text=True,
        timeout=5,
    )
    ticks = json.loads(output)
    assert ticks == np.array(expected, dtype="datetime64[ms]").astype(np.int64).tolist()
