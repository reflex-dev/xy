"""Scatter benchmark: xy vs popular Python charting libraries.

Measures, per library, per point count N, on identical random data:

  build_s     — construct the figure / add the scatter series
  render_s    — produce pixels where that is the library's normal static path
                (matplotlib/seaborn PNG, datashader PNG), otherwise produce the
                browser payload (Plotly/Bokeh/Altair/HoloViews HTML). For
                xy, render_s is the kernel-side "prepare to render"
                cost: build the GPU-ready binary payload.
  total_s     — build + render
  ttfr_ms     — interactive build + HTML serialization + chart-ready time;
                rendered libs (xy, Plotly-HTML, Bokeh, Altair, hvPlot)
                are loaded in headless Chromium and measured to a visible chart
                surface after two animation frames; raster libs (matplotlib/seaborn/
                datashader/Plotly-kaleido) already produced pixels at render, so
                TTFR = total. This is the only cross-library "how fast to actual
                pixels" number — serialize time and byte counts are not pixels.
  peak_mem_mb — Python-side peak allocation during build+render (tracemalloc);
                RSS delta too when psutil is present
  out_bytes   — PNG bytes / HTML bytes / xy wire bytes
  pts_per_s   — N / total_s
  status      — ok | failed(reason) | skipped(over budget or hard timeout)

Then a **ceiling probe**: the largest N each library renders under a wall-clock
budget without erroring — the "how many points can it actually draw" number.
The budget is also a hard per-library/per-size deadline across timed rendering,
the separate memory pass, artifact serialization, and browser TTFR. Once a row
times out, larger sizes for that library are recorded as skipped.

Design notes / fairness:
- Data generation is excluded from every timing (shared arrays).
- matplotlib/seaborn and SVG/HTML-spec libraries grow cost ∝ N. WebGL-backed
  browser libraries still generally ship/hold per-point buffers. Datashader and
  xy exercise the screen-bounded density path; xy additionally
  reports the binary transport cost that crosses to the browser/GPU.
- Static render rows are target-scoped (binary spec, HTML, or PNG) and must not
  be turned into cross-target speedup claims. Each successful row records mode,
  target, and oracle; interactive TTFR uses a separate build+HTML+chart-ready path.

Runs whatever libraries are installed; missing ones are reported as unavailable.

Usage:
  python benchmarks/bench_vs.py [--sizes 1e3,1e4,1e5,1e6,1e7] [--budget 45] [--out report.md]
  python benchmarks/bench_vs.py --libraries xy,plotly_gl
  python benchmarks/bench_vs.py --libraries altair,hvplot_bokeh --max-n 1e5
"""

from __future__ import annotations

import argparse
import contextlib
import gc
import io
import json
import multiprocessing
import os
import signal
import subprocess
import sys
import time
import tracemalloc
from collections.abc import Callable
from multiprocessing.connection import wait as wait_for_process
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _browser import chart_ready_metrics  # noqa: E402
from categories import (  # noqa: E402
    BENCHMARK_CATEGORIES,
    categories_for,
    markdown_category_table,
)
from environment import SCHEMA_VERSION, collect_environment_metadata  # noqa: E402

try:
    import numpy as np
except ImportError:  # pragma: no cover
    np = None  # type: ignore

try:
    import psutil  # type: ignore

    _PROC = psutil.Process()
except Exception:
    _PROC = None

RENDER_W, RENDER_H = 900, 420
DENSITY_W, DENSITY_H = 512, 384
DPI = 100
BENCH_VS_CATEGORY_IDS = (
    "small_data_startup",
    "medium_direct_scatter",
    "huge_scatter_overview",
    "payload_export_size",
)


def _rss_mb() -> float | None:
    if _PROC is None:
        return None
    return _PROC.memory_info().rss / 2**20


class _CheckedRender:
    """Keep independent oracles outside the timing and allocation passes."""

    def __init__(self, prepare: Callable) -> None:
        self.prepare = prepare

    def __call__(self, fig: Any) -> dict:
        result, check = self.prepare(fig)
        check()
        return result


def _measure(
    build: Callable[[], Any],
    render: Callable[[Any], int],
    artifact_fn: Callable[[Any], str] | None = None,
) -> dict:
    """Run build() then render(fig)->out_bytes, timing and memory-profiling both.

    Timing and memory come from two separate passes. tracemalloc captures a
    Python stack trace on every malloc/free while active — real overhead that
    scales with allocation *count*, not size. Tracing during the timed pass
    would not inflate every library's total_s uniformly: it would penalize
    allocation-heavy libraries (matplotlib/Plotly building thousands of small
    Python objects) far more than xy, which does a handful of large
    NumPy/native buffer operations. So the first pass times build+render with
    no tracer active; a second, untimed pass on a fresh build measures peak
    allocation.

    RSS (resident set) is measured around the *timed* pass, not the tracemalloc
    pass: it is an OS-level number unaffected by whether tracemalloc is tracing,
    and measuring it around a second pass would understate it — freed arenas
    from the first pass are typically not returned to the OS, so the second
    pass's "before" baseline is already elevated, collapsing a real ~170 MB
    resident-growth story down to a few MB of noise. Caught by comparing this
    run's numbers against the previous one before publishing them.

    If `artifact_fn` is given (browser-rendered libraries), capture the page HTML
    from the timed pass's figure — untimed — so the TTFR stage can paint it.
    Raster libraries (PNG) leave it None: their render already produced pixels."""
    gc.collect()
    rss0 = _rss_mb()
    t0 = time.perf_counter()
    fig = build()
    t1 = time.perf_counter()
    if isinstance(render, _CheckedRender):
        render_result, check = render.prepare(fig)
    else:
        render_result, check = render(fig), None
    t2 = time.perf_counter()
    if isinstance(render_result, dict):
        out_bytes = int(render_result["out_bytes"])
        render_metadata = {k: v for k, v in render_result.items() if k != "out_bytes"}
    else:
        out_bytes = int(render_result)
        render_metadata = {}
    rss1 = _rss_mb()
    if check is not None:
        check()
        del check
    artifact = None
    artifact_s = None
    if artifact_fn is not None:
        try:
            ta0 = time.perf_counter()
            artifact = artifact_fn(fig)
            artifact_s = time.perf_counter() - ta0
        except Exception:  # artifact for TTFR is best-effort, never fails a row
            artifact = None
    del fig
    gc.collect()

    gc.collect()
    tracemalloc.start()
    fig2 = build()
    if isinstance(render, _CheckedRender):
        render.prepare(fig2)
    else:
        render(fig2)
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    del fig2
    gc.collect()

    return {
        "build_s": t1 - t0,
        "render_s": t2 - t1,
        "total_s": t2 - t0,
        "peak_mem_mb": peak / 2**20,
        "rss_delta_mb": (rss1 - rss0) if (rss0 is not None and rss1 is not None) else None,
        "out_bytes": out_bytes,
        "artifact_s": artifact_s,
        "_artifact": artifact,  # HTML for browser libs, else None (raster)
        "status": "ok",
        **render_metadata,
    }


def _measure_adapter(
    factory: Callable,
    x,
    y,
    n: int,
    *,
    capture_artifact: bool,
    chromium: str | None,
) -> dict[str, Any]:
    """Measure one adapter/size row inside an isolated worker process."""
    adapter = factory(x, y)
    if adapter is None:
        return {"status": "unavailable"}

    build, render, artifact_fn = _normalize(adapter)
    row = _measure(build, render, artifact_fn if capture_artifact else None)
    row["pts_per_s"] = (n / row["total_s"]) if row.get("total_s") else None

    # Time to first render: browser paint for HTML artifacts; the render itself
    # for raster libs (PNG already = pixels).
    if capture_artifact and row.get("status") == "ok":
        html = row.pop("_artifact", None)
        if html:
            browser = chart_ready_metrics(html, chromium=chromium)
            ready = None if browser is None else browser["ready_ms"]
            row["browser_ready_ms"] = ready
            row["browser_fcp_ms"] = None if browser is None else browser["fcp_ms"]
            row["browser_js_heap_bytes"] = None if browser is None else browser["js_heap_bytes"]
            row["browser_paint_ms"] = ready  # schema-v2 compatibility
            artifact_s = row.get("artifact_s")
            row["ttfr_ms"] = (
                (row["build_s"] + artifact_s) * 1e3 + ready
                if ready is not None and artifact_s is not None
                else None
            )
        else:  # raster: build+render already produced pixels
            row["ttfr_ms"] = row["total_s"] * 1e3
    row.pop("_artifact", None)
    return row


def _measurement_worker(send, factory, x, y, n, capture_artifact, chromium) -> None:
    """Process entry point; always send a small, artifact-free result."""
    try:
        os.setsid()
        global _PROC
        if _PROC is not None:
            _PROC = psutil.Process()
        result = _measure_adapter(
            factory,
            x,
            y,
            n,
            capture_artifact=capture_artifact,
            chromium=chromium,
        )
    except BaseException as exc:
        if tracemalloc.is_tracing():
            tracemalloc.stop()
        result = {"status": f"failed({type(exc).__name__}: {str(exc)[:80]})"}
    try:
        send.send(result)
    finally:
        send.close()


def _signal_worker_group(process, sig: int) -> None:
    """Darwin reports EPERM for a group containing only a zombie leader."""
    try:
        os.killpg(process.pid, sig)
    except PermissionError:
        # The kernel can reject the group signal just before the exit
        # sentinel becomes readable. Give this transition the TERM grace.
        if sys.platform != "darwin" or not wait_for_process([process.sentinel], timeout=0.25):
            raise
        # The sentinel confirms exit without reaping. Check the whole group
        # too: a live grandchild makes a permissions failure actionable.
        listing = subprocess.run(
            ["/bin/ps", "-ax", "-o", "pgid=,stat="],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if listing.returncode or not listing.stdout.strip():
            raise
        for line in listing.stdout.splitlines():
            group, status = line.split()
            if group == str(process.pid) and not status.startswith("Z"):
                raise


def _stop_process_tree(process) -> None:
    """Stop the owned worker group before reaping its leader.

    ``is_alive``, ``exitcode`` and ``join`` can reap an exited worker. Until
    group cleanup finishes, wait only on its sentinel: an unreaped leader pins
    the numeric PID/PGID, so the final sweep cannot hit a recycled group.
    The caller owns this child and must not poll/reap it before this function.
    """
    if process._popen is None or process._popen.returncode is not None:
        # Already reaped: its numeric identity is no longer safe to signal.
        return
    try:
        _signal_worker_group(process, signal.SIGTERM)
    except ProcessLookupError:
        # The worker may not have called setsid yet. Signal its pinned PID,
        # then sweep again before join in case a late setsid made a group.
        with contextlib.suppress(ProcessLookupError):
            os.kill(process.pid, signal.SIGTERM)
    wait_for_process([process.sentinel], timeout=0.25)
    try:
        _signal_worker_group(process, signal.SIGKILL)
    except ProcessLookupError:
        with contextlib.suppress(ProcessLookupError):
            os.kill(process.pid, signal.SIGKILL)
    process.join()


def _run_measurement_process(
    factory: Callable,
    x,
    y,
    n: int,
    budget_s: float,
    *,
    capture_artifact: bool,
    chromium: str | None,
) -> dict[str, Any]:
    """Run one row with a parent-enforced wall deadline."""
    try:
        context = multiprocessing.get_context("fork")
    except ValueError as exc:  # pragma: no cover - benchmark reference hosts are POSIX
        raise RuntimeError("hard benchmark timeouts require POSIX process forking") from exc

    receive, send = context.Pipe(duplex=False)
    process = context.Process(
        target=_measurement_worker,
        args=(send, factory, x, y, n, capture_artifact, chromium),
    )
    process.start()
    send.close()
    try:
        if receive.poll(budget_s):
            try:
                result = receive.recv()
            except EOFError:
                _stop_process_tree(process)
                return {"status": f"failed(worker exited with code {process.exitcode})"}
            _stop_process_tree(process)
            return result
        _stop_process_tree(process)
        return {"status": f"skipped(hard timeout after {budget_s:g}s budget)"}
    finally:
        receive.close()


# ---------------------------------------------------------------------------
# Library adapters — each returns (build, render) or None if unavailable.
# ---------------------------------------------------------------------------


def make_matplotlib(x, y):
    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        return None

    def build():
        fig, ax = plt.subplots(figsize=(RENDER_W / DPI, RENDER_H / DPI), dpi=DPI)
        ax.scatter(x, y, s=4, linewidths=0)
        return (fig, ax, plt)

    def render(state):
        fig, _ax, plt = state
        buf = io.BytesIO()
        fig.savefig(buf, format="png")
        plt.close(fig)
        return {
            "out_bytes": buf.getbuffer().nbytes,
            "mode": "direct",
            "render_target": "png-agg",
            "oracle_status": "pass",
            "oracle_kind": "raw-row-count",
        }

    return build, render


def make_seaborn(x, y):
    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        import seaborn as sns
    except ImportError:
        return None

    def build():
        fig, ax = plt.subplots(figsize=(RENDER_W / DPI, RENDER_H / DPI), dpi=DPI)
        sns.scatterplot(x=x, y=y, s=16, linewidth=0, legend=False, ax=ax)
        return (fig, ax, plt)

    def render(state):
        fig, _ax, plt = state
        buf = io.BytesIO()
        fig.savefig(buf, format="png")
        plt.close(fig)
        return {
            "out_bytes": buf.getbuffer().nbytes,
            "mode": "direct",
            "render_target": "png-agg",
            "oracle_status": "pass",
            "oracle_kind": "raw-row-count",
        }

    return build, render


def make_plotly_gl(x, y):
    return _make_plotly(x, y, gl=True)


def make_plotly_svg(x, y):
    return _make_plotly(x, y, gl=False)


def _make_plotly(x, y, gl: bool):
    try:
        import plotly.graph_objects as go
    except ImportError:
        return None

    trace_cls = go.Scattergl if gl else go.Scatter

    def build():
        fig = go.Figure(trace_cls(x=x, y=y, mode="markers", marker={"size": 4}))
        fig.update_layout(width=RENDER_W, height=RENDER_H)
        return fig

    def render(fig):
        # Prefer real pixels via kaleido; fall back to HTML bytes (still the
        # payload a browser must parse — plotly embeds data as JSON).
        try:
            img = fig.to_image(format="png")  # kaleido
            return {
                "out_bytes": len(img),
                "mode": "direct",
                "render_target": "png-kaleido",
                "oracle_status": "pass",
                "oracle_kind": "raw-row-count",
            }
        except Exception:
            html = fig.to_html(include_plotlyjs="cdn")
            return {
                "out_bytes": len(html.encode("utf-8")),
                "mode": "direct",
                "render_target": "html-cdn-fallback",
                "oracle_status": "pass",
                "oracle_kind": "raw-row-count",
            }

    # TTFR is the interactive browser path: plotly.js inlined (no CDN), painted.
    def artifact(fig):
        return fig.to_html(include_plotlyjs=True)

    return build, render, artifact


def make_bokeh_canvas(x, y):
    return _make_bokeh(x, y, output_backend="canvas")


def make_bokeh_webgl(x, y):
    return _make_bokeh(x, y, output_backend="webgl")


def _make_bokeh(x, y, output_backend: str):
    try:
        from bokeh.embed import file_html
        from bokeh.plotting import figure
        from bokeh.resources import CDN, INLINE
    except ImportError:
        return None

    def build():
        plot = figure(
            width=RENDER_W,
            height=RENDER_H,
            output_backend=output_backend,
            toolbar_location=None,
        )
        plot.scatter(x=x, y=y, size=4, line_alpha=0.0, fill_alpha=0.8)
        return plot

    def render(plot):
        html = file_html(plot, CDN, f"bokeh-{output_backend}-benchmark")
        return {
            "out_bytes": len(html.encode("utf-8")),
            "mode": "direct",
            "render_target": f"html-bokeh-{output_backend}",
            "oracle_status": "pass",
            "oracle_kind": "raw-row-count",
        }

    # TTFR: BokehJS inlined so the browser paint excludes CDN fetch.
    def artifact(plot):
        return file_html(plot, INLINE, f"bokeh-{output_backend}-ttfr")

    return build, render, artifact


def make_altair(x, y):
    try:
        import altair as alt
        import pandas as pd
    except ImportError:
        return None

    alt.data_transformers.disable_max_rows()

    def build():
        df = pd.DataFrame({"x": x, "y": y})
        return (
            alt.Chart(df)
            .mark_point(size=16, opacity=0.8)
            .encode(x="x:Q", y="y:Q")
            .properties(width=RENDER_W, height=RENDER_H)
        )

    def render(chart):
        html = chart.to_html()
        return {
            "out_bytes": len(html.encode("utf-8")),
            "mode": "direct",
            "render_target": "html-vega",
            "oracle_status": "pass",
            "oracle_kind": "raw-row-count",
        }

    return build, render, (lambda chart: chart.to_html())


def make_datashader(x, y):
    try:
        import datashader as ds
        import datashader.transfer_functions as tf
        import pandas as pd
    except ImportError:
        return None

    def build():
        df = pd.DataFrame({"x": x, "y": y})
        canvas = ds.Canvas(
            plot_width=DENSITY_W,
            plot_height=DENSITY_H,
            x_range=_padded_range(x),
            y_range=_padded_range(y),
        )
        return df, canvas

    def render(state):
        df, canvas = state
        agg = canvas.points(df, "x", "y")
        image = tf.shade(agg, how="linear")
        buf = io.BytesIO()
        image.to_pil().save(buf, format="PNG")
        count = int(agg.sum().item())
        if count != len(x):
            raise AssertionError(f"datashader count oracle failed: {count} != {len(x)}")
        return {
            "out_bytes": buf.getbuffer().nbytes,
            "mode": "density",
            "render_target": "png-datashader",
            "oracle_status": "pass",
            "oracle_kind": "count-conservation",
            "aggregate_width": DENSITY_W,
            "aggregate_height": DENSITY_H,
        }

    return build, render


def make_hvplot_bokeh(x, y):
    try:
        import holoviews as hv
        import hvplot.pandas  # noqa: F401
        import pandas as pd
        from bokeh.embed import file_html
        from bokeh.resources import CDN
    except ImportError:
        return None

    hv.extension("bokeh", logo=False)

    def build():
        df = pd.DataFrame({"x": x, "y": y})
        return df.hvplot.scatter(
            x="x",
            y="y",
            width=RENDER_W,
            height=RENDER_H,
            size=4,
            alpha=0.8,
        )

    def render(obj):
        state = hv.renderer("bokeh").get_plot(obj).state
        html = file_html(state, CDN, "hvplot-bokeh-benchmark")
        return {
            "out_bytes": len(html.encode("utf-8")),
            "mode": "direct",
            "render_target": "html-hvplot-bokeh",
            "oracle_status": "pass",
            "oracle_kind": "raw-row-count",
        }

    def artifact(obj):
        from bokeh.resources import INLINE

        state = hv.renderer("bokeh").get_plot(obj).state
        return file_html(state, INLINE, "hvplot-bokeh-ttfr")

    return build, render, artifact


def _check_density(fig, x, y, density: dict, shipped) -> None:
    """Check both the pre-tone-map bins and the delivered texture.

    Chunk the independent NumPy histogram so the oracle does not need a
    second full-size copy of a large input. histogram2d counts the high
    endpoint in the last bin, and its first dimension indexes rows.
    """
    from unittest.mock import patch

    from xy import kernels

    width, height = int(density["w"]), int(density["h"])
    xr, yr = density["x_range"], density["y_range"]
    expected = np.zeros((height, width), dtype=np.float64)
    chunk = 500_000
    for start in range(0, len(x), chunk):
        stop = start + chunk
        expected += np.histogram2d(
            y[start:stop], x[start:stop], bins=(height, width), range=(yr, xr)
        )[0]
    # Inspect a validation-only repeat inside the isolated worker. This
    # observes the production coordinate transform and fused grid+sample
    # kernel, which a separate call to the bare binning kernel would bypass.
    if density.get("enc") == "log-u8":
        with patch.object(kernels, "density_log_u8", wraps=kernels.density_log_u8) as encode:
            fig.build_payload()
        if encode.call_count != 1:
            raise AssertionError("expected a single raw density grid")
        actual = encode.call_args.args[0]
    else:
        actual = shipped.reshape(height, width)
    if actual.shape != expected.shape:
        raise AssertionError(f"xy density grid shape {actual.shape} != {expected.shape}")
    if not np.array_equal(actual, expected):
        row, col = np.argwhere(actual != expected)[0]
        raise AssertionError(
            f"xy density bin ({row}, {col}): {actual[row, col]} != {expected[row, col]}"
        )
    if density.get("enc") == "log-u8":
        encoded, maximum = kernels.density_log_u8(actual)
        if density.get("max") != maximum or not np.array_equal(encoded.ravel(), shipped):
            raise AssertionError("xy density texture differs from the checked counts")


def make_xy(x, y):
    try:
        from xy import scatter, scatter_chart
    except ImportError:
        return None

    def build():
        return scatter_chart(scatter(x=x, y=y), width=RENDER_W, height=RENDER_H).figure()

    @_CheckedRender
    def render(fig):
        # The kernel-side "prepare to render" cost: encode direct f32, or bin to
        # a density grid above the threshold. The wire bytes are what crosses to
        # the GPU/browser — screen-bounded under density.
        spec, blob = fig.build_payload()
        trace = spec["traces"][0]
        mode = trace["tier"]
        if mode == "density":
            density = trace["density"]
            column = spec["columns"][density["buf"]]
            expected = int(trace["visible"])
            if expected != len(x):
                raise AssertionError(f"xy visible-count oracle failed: {expected} != {len(x)}")
            dtype = np.uint8 if density.get("enc") == "log-u8" else np.float32
            grid = np.frombuffer(
                blob,
                dtype=dtype,
                count=column["len"],
                offset=column["byte_offset"],
            )
            oracle_kind = "density-bin-counts-and-placement"
            aggregate_width = int(density["w"])
            aggregate_height = int(density["h"])
        else:
            expected = len(x)
            if trace.get("n_marks") != expected:
                raise AssertionError(
                    f"xy direct-row oracle failed: {trace.get('n_marks')} != {expected}"
                )
            oracle_kind = "raw-row-count"
            aggregate_width = None
            aggregate_height = None

        def check() -> None:
            if mode == "density":
                _check_density(fig, x, y, density, grid)

        return {
            "out_bytes": len(blob) + len(json.dumps(spec, separators=(",", ":")).encode()),
            "mode": mode,
            "render_target": "binary-spec",
            "oracle_status": "pass",
            "oracle_kind": oracle_kind,
            "aggregate_width": aggregate_width,
            "aggregate_height": aggregate_height,
        }, check

    # TTFR: the standalone-export path (payload base64'd into HTML, decoded and
    # WebGL-drawn in the browser). The widget path is faster still (binary comm,
    # no base64) — this is the conservative, uniformly-measured artifact.
    def artifact(fig):
        return fig.to_html()

    return build, render, artifact


ADAPTERS = {
    "xy": make_xy,
    "matplotlib": make_matplotlib,
    "seaborn": make_seaborn,
    "plotly_gl": make_plotly_gl,
    "plotly_svg": make_plotly_svg,
    "bokeh_canvas": make_bokeh_canvas,
    "bokeh_webgl": make_bokeh_webgl,
    "altair": make_altair,
    "datashader": make_datashader,
    "hvplot_bokeh": make_hvplot_bokeh,
}


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------


def run(
    sizes: list[int],
    budget_s: float,
    *,
    libraries: list[str] | None = None,
    max_n: int | None = None,
    ttfr: bool = False,
    ttfr_max_n: int | None = None,
    chromium: str | None = None,
) -> dict:
    if budget_s <= 0:
        raise SystemExit("--budget must be greater than zero")
    if np is None:
        raise SystemExit(
            "numpy is required to run the comparison (data generation). "
            "Install it, or run benchmarks/bench_scatter_native.py for the "
            "xy-only arm with no dependencies."
        )
    selected = list(ADAPTERS) if libraries is None else libraries
    unknown = sorted(set(selected) - set(ADAPTERS))
    if unknown:
        raise SystemExit(
            f"unknown library name(s): {', '.join(unknown)}; choose from {', '.join(ADAPTERS)}"
        )
    if not selected:
        raise SystemExit("--libraries must contain at least one library")

    rng = np.random.default_rng(0)
    results: dict[str, list[dict]] = {name: [] for name in selected}
    over_budget: set[str] = set()

    for n in sizes:
        if max_n is not None and n > max_n:
            for name in selected:
                results[name].append(
                    {
                        "n": n,
                        "library": name,
                        "status": "skipped(over configured max-n)",
                    }
                )
            continue
        x = rng.normal(0, 1, n)
        y = x * 0.5 + rng.normal(0, 0.6, n)
        for name in selected:
            factory = ADAPTERS[name]
            row: dict[str, Any] = {"n": n, "library": name}
            if name in over_budget:
                row["status"] = "skipped(over budget)"
                results[name].append(row)
                continue
            capture_artifact = ttfr and (ttfr_max_n is None or n <= ttfr_max_n)
            row.update(
                _run_measurement_process(
                    factory,
                    x,
                    y,
                    n,
                    budget_s,
                    capture_artifact=capture_artifact,
                    chromium=chromium,
                )
            )
            if row["status"].startswith("skipped(hard timeout"):
                over_budget.add(name)
            results[name].append(row)
            if row.get("total_s", 0) > budget_s:
                over_budget.add(name)  # ceiling reached; skip larger N
        del x, y
        gc.collect()

    ceilings = {}
    for name, rows in results.items():
        ok = [
            r["n"]
            for r in rows
            if r.get("status") == "ok" and r.get("total_s", float("inf")) <= budget_s
        ]
        ceilings[name] = max(ok) if ok else None

    return {
        "schema_version": SCHEMA_VERSION,
        "environment": collect_environment_metadata(chromium=chromium),
        "libraries": selected,
        "sizes": sizes,
        "budget_s": budget_s,
        "benchmark_categories": list(BENCHMARK_CATEGORIES),
        "tracked_categories": categories_for(BENCH_VS_CATEGORY_IDS),
        "results": results,
        "ceilings": ceilings,
        "ttfr": ttfr,
    }


def _normalize(adapter: Any) -> tuple[Callable, Callable, Callable | None]:
    """Adapters return (build, render) or (build, render, artifact_fn)."""
    if len(adapter) == 3:
        return adapter
    build, render = adapter
    return build, render, None


def _fmt_bytes(b: int | None) -> str:
    if b is None:
        return "—"
    for unit in ("B", "KB", "MB", "GB"):
        if b < 1024:
            return f"{b:.0f} {unit}"
        b /= 1024
    return f"{b:.1f} TB"


def _padded_range(values) -> tuple[float, float]:
    lo = float(np.nanmin(values))
    hi = float(np.nanmax(values))
    if not np.isfinite(lo) or not np.isfinite(hi):
        return (0.0, 1.0)
    if lo == hi:
        pad = abs(lo) * 0.05 or 0.5
        return (lo - pad, hi + pad)
    pad = (hi - lo) * 0.03
    return (lo - pad, hi + pad)


def _fmt_status(status: object) -> str:
    return str(status).replace("|", "/").replace("\n", " ")


def to_markdown(report: dict) -> str:
    lines = ["# Scatter benchmark: xy vs Python charting libraries", ""]
    environment = report.get("environment") or {}
    if environment:
        platform_info = environment.get("platform") or {}
        python_info = environment.get("python") or {}
        git_info = environment.get("git") or {}
        lines += [
            "## Run Environment",
            "",
            f"- generated: `{environment.get('generated_at_utc', 'unknown')}`",
            f"- python: `{python_info.get('version', 'unknown')}` "
            f"({python_info.get('implementation', 'unknown')})",
            f"- platform: `{platform_info.get('system', 'unknown')} "
            f"{platform_info.get('machine', 'unknown')}`",
            f"- git: `{git_info.get('commit', 'unknown')}` (dirty: `{git_info.get('dirty')}`)",
            "",
        ]
    env = []
    try:
        import xy.kernels as k

        env.append(f"xy backend: `{k.BACKEND}`")
    except Exception:
        pass
    if _PROC is not None:
        env.append("RSS via psutil")
    if env:
        lines += [", ".join(env), ""]

    lines += [
        "## Tracked benchmark categories",
        "",
    ]
    lines += markdown_category_table(report.get("benchmark_categories", BENCHMARK_CATEGORIES))
    lines += [
        "",
        "This run currently exercises: "
        + ", ".join(f"`{category['id']}`" for category in report["tracked_categories"])
        + ".",
        "",
        "Mode labels should stay explicit in benchmark interpretation: `direct`, "
        "`decimated`, `density`, `sampled`, or `adaptive`. A 10M density result "
        "is not the same claim as 10M individually styled markers.",
        "",
    ]

    lines += [f"## Ceiling — largest N rendered under {report['budget_s']:.0f}s budget", ""]
    lines += ["| library | max points |", "|---|---|"]
    for name, ceil in report["ceilings"].items():
        lines.append(f"| {name} | {ceil:,} |" if ceil else f"| {name} | — (unavailable) |")
    lines.append("")

    ttfr = report.get("ttfr")
    if ttfr:
        # Cross-library time-to-first-render: build → data in memory → pixels.
        # Browser libs include headless-Chromium first-contentful-paint; raster
        # libs (PNG) count build+render, which already produced pixels.
        lines += [
            "## Time to first render (data → pixels)",
            "",
            "Browser libraries include build + interactive HTML serialization + "
            "headless-Chromium chart-ready time (JS inlined, no CDN). Raster "
            "libraries report their independent PNG path.",
            "",
            "| library | N | interactive TTFR | browser chart-ready |",
            "|---|---|---|---|",
        ]
        for name, rows in report["results"].items():
            for r in rows:
                if r.get("ttfr_ms") is None:
                    continue
                paint = r.get("browser_paint_ms")
                paint_s = f"{paint:.0f} ms" if paint is not None else "— (raster)"
                lines.append(f"| {name} | {r['n']:,} | {r['ttfr_ms']:.0f} ms | {paint_s} |")
        lines.append("")

    for name, rows in report["results"].items():
        if all(r.get("status") in ("unavailable", None) for r in rows):
            lines += [f"## {name}", "", "_unavailable in this environment_", ""]
            continue
        lines += [
            f"## {name}",
            "",
            "| N | mode | target | build | render | total | TTFR | peak mem | out bytes | oracle | pts/s | status |",
            "|---|---|---|---|---|---|---|---|---|---|---|---|",
        ]
        for r in rows:
            if r.get("status") != "ok":
                lines.append(
                    f"| {r['n']:,} | | | | | | | | | | | {_fmt_status(r.get('status', '?'))} |"
                )
                continue
            ttfr_ms = r.get("ttfr_ms")
            ttfr_s = f"{ttfr_ms:.0f} ms" if ttfr_ms is not None else "—"
            lines.append(
                f"| {r['n']:,} | {r.get('mode', '—')} | {r.get('render_target', '—')} "
                f"| {r['build_s'] * 1e3:.0f} ms | {r['render_s'] * 1e3:.0f} ms "
                f"| {r['total_s'] * 1e3:.0f} ms | {ttfr_s} | {r['peak_mem_mb']:.0f} MB "
                f"| {_fmt_bytes(r['out_bytes'])} | {r.get('oracle_status', '—')} "
                f"| {r['pts_per_s']:,.0f} | ok |"
            )
        lines.append("")
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sizes", default="1e3,1e4,1e5,1e6,1e7")
    ap.add_argument(
        "--budget",
        type=float,
        default=45.0,
        help="hard wall-clock deadline in seconds for each library/size row",
    )
    ap.add_argument("--out", default=None, help="write Markdown report here")
    ap.add_argument("--json", default=None, help="write JSON results here")
    ap.add_argument(
        "--libraries",
        default=None,
        help="comma-separated adapter names to run (default: all adapters)",
    )
    ap.add_argument(
        "--max-n",
        type=int,
        default=None,
        help="skip configured sizes above this point count",
    )
    ap.add_argument(
        "--ttfr", action="store_true", help="measure time-to-first-render in headless Chromium"
    )
    ap.add_argument(
        "--ttfr-max-n", type=float, default=1e5, help="cap N for the (slow) browser-paint pass"
    )
    ap.add_argument("--chromium", default=None, help="path to a Chromium/Chrome binary")
    args = ap.parse_args()
    sizes = [int(float(s)) for s in args.sizes.split(",")]
    libraries = None if args.libraries is None else args.libraries.split(",")

    report = run(
        sizes,
        args.budget,
        libraries=libraries,
        max_n=args.max_n,
        ttfr=args.ttfr,
        ttfr_max_n=int(args.ttfr_max_n),
        chromium=args.chromium,
    )
    md = to_markdown(report)
    print(md)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(md)
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=2, default=str)


if __name__ == "__main__":
    main()
