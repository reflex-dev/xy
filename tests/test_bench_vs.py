from __future__ import annotations

import signal
import time
from multiprocessing.connection import Connection

import benchmarks.bench_vs as bench_vs


def test_run_marks_sizes_above_max_n_as_skipped(monkeypatch) -> None:
    monkeypatch.setattr(bench_vs, "ADAPTERS", {"fake": lambda _x, _y: None})

    report = bench_vs.run([10, 100], 45.0, libraries=["fake"], max_n=10)

    assert [row["status"] for row in report["results"]["fake"]] == [
        "unavailable",
        "skipped(over configured max-n)",
    ]


def _observe_deadline(monkeypatch):
    """Observe the real wait, stop request and worker exit independently of fork latency."""
    waits = []
    stops = []
    poll = Connection.poll
    stop = bench_vs._stop_process_tree

    def recording_poll(receiver, timeout=0.0):
        waits.append((timeout, time.monotonic()))
        return poll(receiver, timeout)

    def recording_stop(process):
        requested = time.monotonic()
        stop(process)
        stops.append((requested, process.exitcode))

    monkeypatch.setattr(Connection, "poll", recording_poll)
    monkeypatch.setattr(bench_vs, "_stop_process_tree", recording_stop)

    def check():
        [(budget, started)] = waits
        [(requested, exitcode)] = stops
        assert budget == 0.02
        assert requested - started < 0.5
        assert exitcode == -signal.SIGTERM

    return check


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

    check_deadline = _observe_deadline(monkeypatch)
    report = bench_vs.run([10, 100], 0.02, libraries=["slow"])

    assert [row["status"] for row in report["results"]["slow"]] == [
        "skipped(hard timeout after 0.02s budget)",
        "skipped(over budget)",
    ]
    check_deadline()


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
    check_deadline = _observe_deadline(monkeypatch)
    report = bench_vs.run([10], 0.02, libraries=["slow"])

    assert report["results"]["slow"][0]["status"] == "skipped(hard timeout after 0.02s budget)"
    check_deadline()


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


def test_group_cleanup_precedes_reaping_even_after_late_setsid(monkeypatch):
    from types import SimpleNamespace

    events = []
    worker = SimpleNamespace(pid=1234, sentinel=99, _popen=SimpleNamespace(returncode=None))

    def join():
        events.append("join")
        worker._popen.returncode = 0

    worker.join = join

    def killpg(pid, sig):
        assert worker._popen.returncode is None, "group identity was already reaped"
        events.append(("group", sig))
        if sig == signal.SIGTERM:
            raise ProcessLookupError

    monkeypatch.setattr(bench_vs.os, "killpg", killpg)
    monkeypatch.setattr(bench_vs.os, "kill", lambda pid, sig: events.append(("pid", sig)))
    monkeypatch.setattr(bench_vs, "wait_for_process", lambda handles, timeout: [worker.sentinel])
    bench_vs._stop_process_tree(worker)
    assert events == [
        ("group", signal.SIGTERM),
        ("pid", signal.SIGTERM),
        ("group", signal.SIGKILL),
        "join",
    ]
    events.clear()
    bench_vs._stop_process_tree(worker)
    assert events == []  # a reaped PID is never used for signalling


def _owned_tree(sender):
    import os
    import subprocess
    import sys

    os.setsid()
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(15)"])

    def on_term(*_args):
        sender.send(child.wait(timeout=0.2))
        raise SystemExit

    signal.signal(signal.SIGTERM, on_term)
    sender.send("ready")
    time.sleep(15)


def test_cleanup_reaches_a_live_worker_and_its_child():
    import multiprocessing

    context = multiprocessing.get_context("fork")
    receive, send = context.Pipe(duplex=False)
    worker = context.Process(target=_owned_tree, args=(send,))
    worker.start()
    send.close()
    try:
        assert receive.poll(5) and receive.recv() == "ready"
        bench_vs._stop_process_tree(worker)
        assert receive.poll(1) and receive.recv() == -signal.SIGTERM
        assert worker.exitcode == 0
    finally:
        bench_vs._stop_process_tree(worker)
        receive.close()


def test_worker_cleanup_only_tolerates_an_exited_empty_darwin_group(monkeypatch):
    from types import SimpleNamespace

    import pytest

    worker = SimpleNamespace(pid=100, sentinel=99)
    listing = SimpleNamespace(stdout="100 Z\n101 R+\n", returncode=0)

    def denied(_pid, _sig):
        raise PermissionError

    monkeypatch.setattr(bench_vs.os, "killpg", denied)
    monkeypatch.setattr(bench_vs.subprocess, "run", lambda *_args, **_kwargs: listing)
    monkeypatch.setattr(bench_vs, "wait_for_process", lambda handles, timeout: handles)
    monkeypatch.setattr(bench_vs.sys, "platform", "linux")
    with pytest.raises(PermissionError):
        bench_vs._signal_worker_group(worker, signal.SIGTERM)
    monkeypatch.setattr(bench_vs.sys, "platform", "darwin")
    bench_vs._signal_worker_group(worker, signal.SIGTERM)
    listing.stdout += "100 S+\n"
    with pytest.raises(PermissionError):
        bench_vs._signal_worker_group(worker, signal.SIGKILL)
    listing.stdout = "100 Z\n"
    monkeypatch.setattr(bench_vs, "wait_for_process", lambda handles, timeout: [])
    with pytest.raises(PermissionError):
        bench_vs._signal_worker_group(worker, signal.SIGTERM)


def test_density_oracle_checks_inclusive_edges_cell_counts_and_shipped_texture():
    from types import SimpleNamespace

    import numpy as np
    import pytest

    from xy import kernels

    x = np.array([0.0, 0.25, 1.0, 0.0, 1.0, 1.0])
    y = np.array([0.0, 0.25, 0.0, 1.0, 1.0, 1.0])
    counts = np.array([[2, 1], [1, 2]], dtype=np.float32)
    density = {"w": 2, "h": 2, "x_range": [0, 1], "y_range": [0, 1], "max": 2, "enc": "log-u8"}
    shipped = kernels.density_log_u8(counts)[0].ravel()
    fig = SimpleNamespace(build_payload=lambda: kernels.density_log_u8(counts))
    bench_vs._check_density(fig, x, y, density, shipped)
    with pytest.raises(AssertionError, match="texture"):
        bench_vs._check_density(fig, x, y, density, np.zeros_like(shipped))
    # Same total and maximum, but two cells trade counts.
    counts[0] = [1, 2]
    with pytest.raises(AssertionError, match="density bin"):
        bench_vs._check_density(fig, x, y, density, shipped)
    counts[1] = 0
    with pytest.raises(AssertionError, match="density bin"):
        bench_vs._check_density(fig, x, y, density, shipped)
