"""Numerical and rendered contracts for native scientific plots."""

from __future__ import annotations

import re
import warnings
from io import BytesIO
from xml.etree import ElementTree

import numpy as np
import pytest

import xy.pyplot as plt


def _export(fig, fmt="png"):
    stream = BytesIO()
    fig.savefig(stream, format=fmt)
    return stream.getvalue()


@pytest.mark.parametrize("shape", [(2, 2), (4, 2), (2, 4), (3, 1)])
@pytest.mark.parametrize("matrix", [True, False])
def test_hist_aligns_weight_series_before_stacking(shape, matrix):
    n = np.prod(shape)
    x = np.arange(n).reshape(shape) % 3
    w = np.arange(1, n + 1).reshape(shape)
    bins = [-0.5, 0.5, 2.5]
    expected = np.cumsum(
        [
            np.histogram(col, bins, weights=weights)[0]
            for col, weights in zip(x.T, w.T, strict=True)
        ],
        axis=0,
    )
    data, weights = (x, w) if matrix else (list(x.T), list(w.T))
    actual, _, _ = plt.hist(data, weights=weights, bins=bins, stacked=True)
    np.testing.assert_array_equal(np.atleast_2d(actual), expected)


@pytest.mark.parametrize("complementary", [False, True])
@pytest.mark.parametrize("repeated", [False, True])
def test_horizontal_ecdf_intervals(complementary, repeated):
    fig, ax = plt.subplots()
    ax.ecdf(
        [1, 1, 4, 9] if repeated else [1, 4, 9],
        weights=[0.5, 0.5, 2, 3] if repeated else [1, 2, 3],
        orientation="horizontal",
        complementary=complementary,
        color="#ff1111",
    )
    svg = ElementTree.fromstring(_export(fig, "svg"))
    (line,) = [p for p in svg.findall(".//{*}path") if "ff1111" in str(p.attrib)]
    vertices = np.array(re.findall(r"[-+0-9.]+", line.get("d")), dtype=float).reshape(-1, 2)
    x, y = vertices.T
    # Evaluate the exported curve between the first two distinct samples.
    target = y.max() - np.ptp(y) / 8
    (i,) = np.flatnonzero((y[:-1] - target) * (y[1:] - target) < 0)
    assert x[i] == pytest.approx(x[i + 1])
    fraction = (x[i] - x.min()) / np.ptp(x)
    assert fraction == pytest.approx(5 / 6 if complementary else 1 / 6, abs=2e-4)


@pytest.mark.parametrize("scale_axis", ["x", "y"])
@pytest.mark.parametrize("explicit", [False, True])
def test_log_hexbin_reduces_decades_and_draws_equal_width_cells(scale_axis, explicit):
    fig, ax = plt.subplots()
    samples = [1, 10, 100, 1000]
    other = [1.0] * 4
    x, y = (samples, other) if scale_axis == "x" else (other, samples)
    extent = (0, 3, 0, 2) if scale_axis == "x" else (0, 2, 0, 3)
    ax.hexbin(
        x,
        y,
        C=[2, 3, 5, 8],
        gridsize=(3, 2) if scale_axis == "x" else (2, 3),
        extent=extent if explicit else None,
        **{f"{scale_axis}scale": "log"},
    )
    trace = ax._build_chart(640, 480).figure().traces[0]
    np.testing.assert_allclose(getattr(trace, scale_axis).values, samples)
    np.testing.assert_array_equal(trace.color_ch.values, [2, 3, 5, 8])
    svg = ElementTree.fromstring(_export(fig, "svg"))
    cells = [p for p in svg.findall(".//{*}polygon") if p.get("stroke-width") == "0.5"]
    assert len(cells) == 4
    vertices = np.array(
        [[pair.split(",") for pair in cell.get("points").split()] for cell in cells], dtype=float
    )
    widths = np.ptp(vertices[:, :, int(scale_axis == "y")], axis=1)
    assert widths[0] > 10
    np.testing.assert_allclose(widths, widths[0], atol=0.01)


def test_log_hexbin_rejects_nonpositive_samples():
    fig, ax = plt.subplots()
    ax.hexbin([0, 1], [1, 2], xscale="log")
    with pytest.raises(ValueError, match="positive"):
        _export(fig)


@pytest.mark.parametrize("n", [8, 15, 32])
@pytest.mark.parametrize("pad", [None, 16, 64])
def test_spectra_window_original_samples_before_padding_or_truncation(n, pad):
    _, ax = plt.subplots()
    x = np.random.default_rng(439).normal(size=n)
    window = np.hanning(n)
    reference = np.fft.rfft(x * window, n=pad)
    result, freq, _ = ax.magnitude_spectrum(x, pad_to=pad)
    np.testing.assert_allclose(freq, np.fft.rfftfreq(pad or n, d=0.5))
    np.testing.assert_allclose(result, np.abs(reference) / window.sum(), atol=1e-11)
    for method in (ax.angle_spectrum, ax.phase_spectrum):
        actual, _, _ = method(x, pad_to=pad)
        np.testing.assert_allclose(np.exp(1j * actual), np.exp(1j * np.angle(reference)), atol=1e-9)


def test_coherence_rejects_one_window_before_plotting():
    _, ax = plt.subplots()
    x, y = np.random.default_rng(13).standard_normal((2, 128))
    with pytest.raises(ValueError, match="two NFFT windows"):
        ax.cohere(x, y, NFFT=128)
    assert not ax.lines
    coherence, _ = ax.cohere(x, y, NFFT=64)
    assert coherence[0] == pytest.approx(0.6389078)


@pytest.mark.parametrize(
    "kind",
    ["psd", "csd", "cohere", "specgram", "angle_spectrum", "phase_spectrum", "magnitude_spectrum"],
)
def test_real_spectral_methods_reject_complex_values_before_casting(kind):
    _, ax = plt.subplots()
    x = np.arange(512.0)
    args = (x, x * 1j) if kind in ("csd", "cohere") else (x * 1j,)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        with pytest.raises(NotImplementedError, match="complex spectra"):
            getattr(ax, kind)(*args)
    assert not ax.lines and not ax.collections


@pytest.mark.parametrize("kind", ["imshow", "tripcolor", "specgram"])
@pytest.mark.parametrize("limit", [{"vmin": -100}, {"vmax": 50}])
def test_single_color_limit_preserves_the_data_endpoint(kind, limit):
    def render(bounds):
        fig, ax = plt.subplots()
        if kind == "imshow":
            source = np.array([[np.nan, 1], [2, 3]])
            ax.imshow(source, interpolation="nearest", **bounds)
        elif kind == "tripcolor":
            source = np.array([1, 2])
            ax.tripcolor(
                [0, 1, 0, 1],
                [0, 0, 1, 1],
                [0, 1, 2, 3],
                triangles=[[0, 1, 2], [1, 2, 3]],
                **bounds,
            )
        else:
            signal = np.random.default_rng(13).normal(size=256)
            power, *_ = ax.specgram(signal, NFFT=16, noverlap=8, **bounds)
            source = 10 * np.log10(power)
        return _export(fig), source

    actual, source = render(limit)
    expected, _ = render({"vmin": np.nanmin(source), "vmax": np.nanmax(source), **limit})
    default, _ = render({})
    assert actual == expected
    assert actual != default


def test_gouraud_uses_vertex_colors_keeps_holes_and_repaints_on_clim():
    fig, ax = plt.subplots()
    values = np.array([0.0, 1.0, 0.0])
    mesh = ax.tripcolor(
        [0, 1, 0], [0, 0, 1], values, triangles=[[0, 1, 2]], shading="gouraud", cmap="gray"
    )
    pixels = mesh._entry["args"][0]
    assert pixels[-1, -1, 3] == 0
    # Only vertex (1, 0) is white. Pixel intensity equals its barycentric weight.
    np.testing.assert_allclose(pixels[1, :, 0][:-1], mesh._entry["kwargs"]["x"][:-1], atol=0.01)
    original = _export(fig)
    values[:] = 1
    mesh.set_clim(0, 2)
    assert _export(fig) != original
    assert mesh._entry["args"][0][1, 2, 0] < 0.01


def test_gouraud_rejects_face_values():
    _, ax = plt.subplots()
    with pytest.raises(ValueError, match="vertex"):
        ax.tripcolor([0, 1, 0], [0, 0, 1], facecolors=[1], triangles=[[0, 1, 2]], shading="gouraud")


@pytest.mark.parametrize("keep", [False, True])
def test_scatter_transform_survives_numeric_color_filtering(keep):
    class Shift:
        def transform(self, points):
            return points + [100.0, 200.0]

    fig, ax = plt.subplots()
    ax.scatter([1, 2, 3], [4, 5, 6], c=[1, np.nan, 3], transform=Shift(), plotnonfinite=keep)
    trace = fig._charts()[0].figure().traces[0]
    np.testing.assert_array_equal(trace.x.values, [101, 102, 103] if keep else [101, 103])
    np.testing.assert_array_equal(trace.y.values, [204, 205, 206] if keep else [204, 206])


@pytest.mark.parametrize(
    ("scale", "options", "x"),
    [
        ("symlog", {"linthresh": 1}, [0, 10, 1]),
        ("asinh", {}, [0, 10, 1]),
        ("logit", {}, [0.1, 0.9, 0.2]),
        ("function", {"functions": (np.square, np.sqrt)}, [0, 10, 1]),
    ],
)
@pytest.mark.parametrize("before", [True, False])
def test_gouraud_scales_project_vertices_before_interpolating(scale, options, x, before):
    fig, ax = plt.subplots()
    if before:
        ax.set_xscale(scale, **options)
    mesh = ax.tripcolor(x, [0, 0, 10], [1, 2, 3], triangles=[[0, 1, 2]], shading="gouraud")
    if not before:
        ax.set_xscale(scale, **options)
    ax.set_yscale("asinh")
    assert ax.get_xlim() == pytest.approx((min(x), max(x)))
    assert ax.get_ylim() == pytest.approx((0, 10))
    mesh.set_clim(0, 4)
    projected = ax.xaxis.get_transform().transform(x)
    expected, ref = plt.subplots()
    ref.tripcolor(
        projected,
        [0, 0, np.arcsinh(10)],
        [1, 2, 3],
        triangles=[[0, 1, 2]],
        shading="gouraud",
        vmin=0,
        vmax=4,
    )
    ax.set_axis_off()
    ref.set_axis_off()
    assert _export(fig) == _export(expected)
    ax.set_xscale("linear")
    assert ax.get_xlim() == pytest.approx((min(x), max(x)))


@pytest.mark.parametrize("bound", [{"vmin": -8}, {"vmax": 18}])
def test_colorbar_created_after_clim_uses_updated_image_limits(bound):
    def render(initial):
        fig, ax = plt.subplots()
        image = ax.imshow(np.arange(9).reshape(3, 3), **initial)
        if initial == bound:
            image.set_clim(0, 10)
        fig.colorbar(image)
        return _export(fig)

    assert render(bound) == render({"vmin": 0, "vmax": 10})


@pytest.mark.parametrize("axis", ["x", "y"])
def test_rejected_scale_change_preserves_all_earlier_entries(axis):
    fig, ax = plt.subplots()
    ax.plot([0.2, 0.4, 0.8], [0.3, 0.7, 0.5])
    ax.tripcolor(
        [0.1, 0.9, 0.1],
        [0.1, 0.1, 0.9],
        [0, 1, 2],
        triangles=[[0, 1, 2]],
        shading="gouraud",
    )
    ax.tripcolor(
        [0, 0.8, 0],
        [0, 0, 0.8],
        [1, 2, 3],
        triangles=[[0, 1, 2]],
        shading="gouraud",
    )
    initial = _export(fig)
    setter = ax.set_xscale if axis == "x" else ax.set_yscale
    with pytest.raises(ValueError, match="finite vertex coordinates"):
        setter("logit")
    setter("linear")
    assert _export(fig) == initial


@pytest.mark.parametrize(
    "kwargs",
    [
        {"norm": "log", "interpolation": "nearest"},
        {"alpha": np.full((3, 3), 0.8), "interpolation": "nearest"},
        {"interpolation_stage": "rgba", "interpolation": "bilinear"},
    ],
)
def test_image_clim_repaints_scalar_pixels_and_preserves_artist(kwargs):
    data = np.arange(1, 10).reshape(3, 3)
    fig, ax = plt.subplots()
    image = ax.imshow(data, vmin=1, vmax=9, **kwargs)
    before = _export(fig)
    image.set_clim(vmax=30)
    actual = _export(fig)
    assert actual != before
    if kwargs.get("norm") == "log":
        assert image.norm(np.sqrt(30)) == pytest.approx(0.5)
    ref, other = plt.subplots()
    other.imshow(data, vmin=1, vmax=30, **kwargs)
    assert actual == _export(ref)
    np.testing.assert_array_equal(image.get_array(), data)
    image.set_data(data)
    assert _export(fig) == actual


def test_invalid_log_clim_preserves_artist_and_colorbar():
    fig, ax = plt.subplots()
    image = ax.imshow([[1, 2], [3, 4]], norm="log", interpolation="nearest")
    fig.colorbar(image)
    before = _export(fig)
    with pytest.raises(ValueError, match="vmin"):
        image.set_clim(0, 8)
    assert _export(fig) == before


@pytest.mark.parametrize("sample", [np.complex128(1 + 2j), complex(1 + 2j)])
def test_object_spectra_reject_complex_sample_before_casting(sample):
    _, ax = plt.subplots()
    x = np.arange(16, dtype=object)
    x[-1] = sample
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        with pytest.raises(NotImplementedError, match="complex spectra"):
            ax.magnitude_spectrum(x)
    assert not ax.lines


def test_boundary_norm_clim_keeps_band_boundaries_and_repaints_pixels():
    mpl = pytest.importorskip("matplotlib")
    from matplotlib.colors import BoundaryNorm

    values = np.asarray([[0.5, 1.5], [2.5, 2.9]])
    colors = mpl.colormaps["viridis"].with_extremes(over="red")
    norm = BoundaryNorm([0, 1, 2, 3], ncolors=colors.N)
    fig, ax = plt.subplots()
    image = ax.imshow(values, cmap=colors, norm=norm, interpolation="nearest")
    fig.colorbar(image)
    before = _export(fig)
    plt.sci(image)
    plt.clim(0, 3)
    assert _export(fig) == before
    image.set_clim(vmax=2)
    assert norm.vmax == 3
    assert ax._colorbar["boundaries"] == [0, 1, 2, 3]
    assert ax._colorbar["band_colors"][-1] == [255, 0, 0]
    updated = _export(fig)
    assert updated != before
    image.set_data(values)
    assert _export(fig) == updated
    image.set_clim((0, 3))
    assert _export(fig) == before
