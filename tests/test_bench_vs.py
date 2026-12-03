from __future__ import annotations

import signal
import time

import benchmarks.bench_vs as bench_vs


def test_run_marks_sizes_above_max_n_as_skipped(monkeypatch) -> None:
    monkeypatch.setattr(bench_vs, "ADAPTERS", {"fake": lambda _x, _y: None})

    report = bench_vs.run([10, 100], 45.0, libraries=["fake"], max_n=10)

    assert [row["status"] for row in report["results"]["fake"]] == [
        "unavailable",
        "skipped(over configured max-n)",
    ]


def test_run_enforces_budget_as_hard_measurement_timeout(monkeypatch) -> None:
    monkeypatch.setattr(
        bench_vs,
        "ADAPTERS",
        {"slow": lambda _x, _y: (lambda: None, lambda _fig: 0)},
    )

    def slow_measure(_build, _render, _artifact):
        time.sleep(1)
        raise AssertionError("the hard deadline did not interrupt the measurement")

    monkeypatch.setattr(bench_vs, "_measure", slow_measure)

    started = time.perf_counter()
    report = bench_vs.run([10, 100], 0.02, libraries=["slow"])
    elapsed = time.perf_counter() - started

    assert [row["status"] for row in report["results"]["slow"]] == [
        "skipped(hard timeout after 0.02s budget)",
        "skipped(over budget)",
    ]
    assert elapsed < 0.5


def test_hard_timeout_stops_a_worker_that_has_not_yet_made_its_group(monkeypatch) -> None:
    # The deadline can expire before the forked worker reaches os.setsid() (a
    # slow fork from a large test process on a loaded runner). Its process
    # group does not exist yet, so killpg finds nothing; the worker itself
    # must still be stopped instead of being left to run out its measurement.
    real_setsid = bench_vs.os.setsid

    def late_setsid():
        time.sleep(0.6)
        real_setsid()

    monkeypatch.setattr(bench_vs.os, "setsid", late_setsid)
    monkeypatch.setattr(
        bench_vs,
        "ADAPTERS",
        {"slow": lambda _x, _y: (lambda: None, lambda _fig: 0)},
    )

    def slow_measure(_build, _render, _artifact):
        time.sleep(1)
        raise AssertionError("the hard deadline did not interrupt the measurement")

    monkeypatch.setattr(bench_vs, "_measure", slow_measure)
    exitcodes = []
    real_stop = bench_vs._stop_process_tree

    def recording_stop(process):
        real_stop(process)
        exitcodes.append(process.exitcode)

    monkeypatch.setattr(bench_vs, "_stop_process_tree", recording_stop)

    started = time.perf_counter()
    report = bench_vs.run([10], 0.02, libraries=["slow"])
    elapsed = time.perf_counter() - started

    assert report["results"]["slow"][0]["status"] == "skipped(hard timeout after 0.02s budget)"
    assert elapsed < 0.5
    # Stopped by the SIGTERM fallback, not by the later SIGKILL escalation.
    assert exitcodes == [-signal.SIGTERM], exitcodes


def test_hard_timeout_includes_browser_ttfr(monkeypatch) -> None:
    monkeypatch.setattr(
        bench_vs,
        "ADAPTERS",
        {"browser": lambda _x, _y: (lambda: None, lambda _fig: 0, lambda _fig: "html")},
    )
    monkeypatch.setattr(
        bench_vs,
        "_measure",
        lambda _build, _render, _artifact: {
            "build_s": 0.001,
            "render_s": 0.001,
            "total_s": 0.002,
            "peak_mem_mb": 1,
            "rss_delta_mb": 1,
            "out_bytes": 1,
            "artifact_s": 0.001,
            "_artifact": "html",
            "status": "ok",
            "mode": "direct",
            "render_target": "html",
            "oracle_status": "pass",
            "oracle_kind": "raw-row-count",
        },
    )

    def slow_browser(_html, *, chromium):
        time.sleep(1)
        raise AssertionError("the hard deadline did not interrupt browser TTFR")

    monkeypatch.setattr(bench_vs, "chart_ready_metrics", slow_browser)

    report = bench_vs.run([10], 0.02, libraries=["browser"], ttfr=True)

    assert report["results"]["browser"][0]["status"] == ("skipped(hard timeout after 0.02s budget)")


def test_run_only_captures_browser_artifact_within_ttfr_cap(monkeypatch) -> None:
    artifact_sizes: list[tuple[int, bool]] = []

    def fake_process(
        _factory,
        _x,
        _y,
        n,
        _budget_s,
        *,
        capture_artifact,
        chromium,
    ):
        assert chromium is None
        artifact_sizes.append((n, capture_artifact))
        return {"status": "unavailable"}

    monkeypatch.setattr(bench_vs, "ADAPTERS", {"fake": lambda _x, _y: None})
    monkeypatch.setattr(bench_vs, "_run_measurement_process", fake_process)

    bench_vs.run([10, 100], 45, libraries=["fake"], ttfr=True, ttfr_max_n=10)

    assert artifact_sizes == [(10, True), (100, False)]
