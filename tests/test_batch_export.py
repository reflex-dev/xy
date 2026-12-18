"""`export.write_images` batch API: contract + browser-free native branch.

The browser branch (persistent CDP session amortizing browser startup) is
exercised by live-browser measurement, not unit tests, matching the repo's
convention that real-browser paths are validated by scripts/*smoke*. These
tests pin the argument contract and the native loop, which need no browser.
"""

from __future__ import annotations

import numpy as np
import pytest

import xy
from xy import export
from xy._figure import Figure


def _fig(seed: int) -> Figure:
    rng = np.random.default_rng(seed)
    return Figure(width=320, height=200).scatter(rng.uniform(0, 1, 500), rng.uniform(0, 1, 500))


def test_write_images_native_batch(tmp_path):
    figs = [_fig(1), _fig(2), _fig(3)]
    paths = [tmp_path / f"chart-{i}.png" for i in range(3)]
    out = export.write_images(figs, paths)
    assert len(out) == 3
    for data, path in zip(out, paths, strict=True):
        assert data[:8] == b"\x89PNG\r\n\x1a\n"
        assert path.read_bytes() == data


def test_write_images_length_mismatch_rejected(tmp_path):
    with pytest.raises(ValueError, match="2 figures but 1 paths"):
        export.write_images([_fig(1), _fig(2)], [tmp_path / "one.png"])


def test_write_images_rejects_bad_engine_and_gl(tmp_path):
    with pytest.raises(ValueError, match="engine"):
        export.write_images([_fig(1)], [tmp_path / "x.png"], engine="webgpu")
    with pytest.raises(ValueError, match="gl"):
        export.write_images([_fig(1)], [tmp_path / "x.png"], gl="metal")
    with pytest.raises(ValueError, match=r"custom_css requires engine=Engine.chromium"):
        export.write_images(
            [_fig(1)],
            [tmp_path / "x.png"],
            engine=export.Engine.default,
            custom_css=".xy { color: red; }",
        )


def test_write_images_auto_engine_routes_custom_css_to_browser(tmp_path, monkeypatch):
    # Engine.auto is deterministic: custom_css needs a real CSS engine, so the
    # batch resolves to the browser path (and reports the dependency clearly
    # when no browser is installed) instead of rejecting the argument.
    monkeypatch.setattr(export, "find_browser", lambda explicit=None: None)
    with pytest.raises(RuntimeError, match="browser image export"):
        export.write_images(
            [_fig(1)],
            [tmp_path / "x.png"],
            custom_css=".xy { color: red; }",
        )


def test_write_images_chromium_engine_is_deprecated_alias(tmp_path, monkeypatch):
    monkeypatch.setattr(export, "find_browser", lambda explicit=None: None)
    with (
        pytest.warns(DeprecationWarning, match="string export engines"),
        pytest.raises(RuntimeError, match="browser image export"),
    ):
        export.write_images(
            [_fig(1)],
            [tmp_path / "x.png"],
            engine="chromium",
        )


def test_write_images_chromium_threads_custom_css(tmp_path, monkeypatch):
    from xy import _chromium

    seen = []

    class FakeSession:
        def __init__(self, *_args, **_kwargs):
            pass

        def close(self):
            pass

        def render_image(self, html, _width, _height, *, format, scale, quality, transparent):
            seen.append((html, format, scale, quality, transparent))
            return b"\x89PNG\r\n\x1a\nbatch"

    monkeypatch.setattr(export, "find_browser", lambda explicit=None: "/fake/chrome")
    monkeypatch.setattr(_chromium, "ChromiumSession", FakeSession)
    css = '[data-xy-slot="title"] { color: rebeccapurple; }'
    path = tmp_path / "x.png"

    result = export.write_images(
        [_fig(1)],
        [path],
        engine=export.Engine.chromium,
        custom_css=css,
    )

    assert result == [path.read_bytes()]
    assert f"<style>{css}</style>" in seen[0][0]
    assert seen[0][1] == "png"
    assert seen[0][2] == 2.0


def _grid():
    return xy.facet_chart(
        xy.scatter("x", "y", size=24, color="#ff0000", opacity=1),
        by="group",
        cols=3,
        width=240,
        height=200,
        data={"x": [1, 1, 1], "y": [2, 2, 2], "group": ["A", "B", "C"]},
    )


@pytest.mark.parametrize("arg", [{"width": 0}, {"height": -1}, {"width": True}, {"height": 0.5}])
def test_batch_dimensions_checked_before_replacing_html(tmp_path, arg):
    saved = tmp_path / "saved.html"
    saved.write_bytes(b"old report")
    with pytest.raises(ValueError, match=r"second\.png"):
        xy.write_images([_fig(1), _fig(2)], [saved, tmp_path / "second.png"], **arg)
    assert saved.read_bytes() == b"old report"


def test_facet_batch_rejects_size_before_writing(tmp_path):
    with pytest.raises(ValueError, match="facet chart"):
        xy.write_images(
            [_fig(1), _grid()], [tmp_path / "first.png", tmp_path / "grid.svg"], width=120
        )
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("fmt", ["html", "png", "svg", "pdf", "jpeg", "webp"])
def test_facet_batch_and_single_files(tmp_path, fmt):
    grid = _grid()
    path = tmp_path / f"chart.{fmt}"
    single = grid.to_html().encode() if fmt == "html" else grid.to_image(fmt, scale=1)
    [image] = xy.write_images([grid], [path], scale=1)
    assert image == path.read_bytes()
    if fmt == "html":
        assert all(f"xy-facet-{i}".encode() in image for i in range(3))
    else:
        assert image == single


def test_narrow_facet_keeps_all_three_marks():
    from io import BytesIO

    from PIL import Image

    chart = _grid()
    grid = chart.figure()
    assert grid.width >= 3 * grid.panel_width + 2 * grid.gap
    pixels = np.asarray(Image.open(BytesIO(chart.to_png(scale=1))).convert("RGB"))
    red = (pixels[:, :, 0] > 230) & (pixels[:, :, 1] < 50) & (pixels[:, :, 2] < 50)
    assert np.count_nonzero(np.diff(red.any(axis=0).astype(int), prepend=0) == 1) == 3


def test_facet_and_plain_chart_share_the_browser(tmp_path, monkeypatch):
    from unittest.mock import Mock

    session = Mock()
    session.render_image.return_value = b"png"
    session.render_pdf.return_value = b"pdf"
    factory = Mock(return_value=session)
    monkeypatch.setattr(export, "_browser_session", factory)
    grid = _grid().figure()
    paths = [tmp_path / name for name in ("one.png", "two.pdf", "three.png")]
    assert xy.write_images([_fig(1), grid, grid], paths, engine=xy.Engine.chromium) == [
        b"png",
        b"pdf",
        b"png",
    ]
    factory.assert_called_once()
    session.close.assert_called_once()
    doc, width, height = session.render_pdf.call_args.args
    assert "xy-facet-2" in doc
    assert (width, height) == (grid.width, grid.grid_height)


def test_tiny_facet_png_keeps_positive_dimensions(tmp_path):
    from io import BytesIO

    from PIL import Image

    grid = _grid()
    path = tmp_path / "grid.png"
    path.write_bytes(grid.to_png(scale=1))
    [data] = xy.write_images([grid], [path], scale=0.001)
    assert data == path.read_bytes() == grid.to_png(scale=0.001)
    with Image.open(BytesIO(data)) as png:
        png.load()
        assert png.size == (1, 1)
