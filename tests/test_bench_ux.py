"""Controlled failures for the shared live-chart measurement contract."""

from __future__ import annotations

import io
import json
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
from benchmarks import _ux_probe


@pytest.mark.parametrize(
    ("case", "expected"),
    [
        ("blank_layers", "render_incorrect"),
        ("transparent_rgb", "render_incorrect"),
        ("layered_marks", "UX_BENCH "),
        ("steady", "UX_BENCH "),
        ("missing", "render_incorrect"),
        ("alpha", "render_unstable"),
    ],
)
def test_home_requires_all_sentinels_and_stable_alpha(case, expected):
    if not shutil.which("node"):
        pytest.skip("Node unavailable")
    # The second sentinel leaves the view during zoom. That is permitted
    # only after a correct home frame has been measured.
    script = """
    global.window = global;
    global.document = {set title(v) {
      if (v.startsWith("UX_SHOT")) __shotDone = true;
      if (v.startsWith("UX_ERROR") || v.startsWith("UX_BENCH")) console.log(v);
    }};
    global.requestAnimationFrame = f => setTimeout(f, 1);
    const scenario = process.argv[1];
    let zoom = false, calls = 0;
    window.__arm = {
      ready: () => true,
      domain: () => ({x0:0, x1:zoom ? .4 : 1, y0:0, y1:1}),
      project: x => x === .75 && (zoom || scenario === "missing") ? null : {px:x*32, py:16},
      readbacks() {
        const data = new Uint8ClampedArray(32*32*4);
        data[(16*32+8)*4+3] = scenario === "alpha" && ++calls%2 ? 100 : 255;
        data[(16*32+24)*4+3] = 255;
        const top = {data, w:32, h:32, topDown:true};
        if (scenario === "blank_layers" || scenario === "layered_marks") {
          if (scenario === "blank_layers") data.fill(0);
          return [{...top, data:new Uint8ClampedArray(data.length).fill(255)}, top];
        }
        if (scenario === "transparent_rgb") {
          data.fill(0);
          data[(16*32+8)*4] = data[(16*32+24)*4] = 255;
        }
        return [top];
      },
      zoomInput: () => { zoom = true; },
    };
    """
    script += _ux_probe.engine_js(
        {
            "sentinels": [[0.25, 0.5], [0.75, 0.5]],
            "load_deadline_ms": 150,
            "settle_deadline_ms": 150,
            "gesture_inputs": 3,
            "gesture_cadence_ms": 5,
        }
    )
    result = subprocess.check_output(["node", "-e", script, case], text=True, timeout=5)
    assert expected in result


@pytest.mark.parametrize(
    ("observed", "status"), [(2, "ok"), (1, "count_mismatch"), (None, "count_mismatch")]
)
def test_final_count_uses_an_independent_window_query(monkeypatch, observed, status):
    domain = dict(x0=-1, y0=0, x1=0.2, y1=1)

    def oracle(url, timeout):
        assert urlparse(url).path == "/oracle"
        assert parse_qs(urlparse(url).query) == {k: [str(v)] for k, v in domain.items()}
        return io.BytesIO(json.dumps({"count": 2}).encode())

    monkeypatch.setattr(_ux_probe.urllib.request, "urlopen", oracle)
    row = dict(status="ok", mode="direct", final_visible=observed, final_domain=domain)
    _ux_probe.check_xy_count(row, 5555)
    assert row["oracle_count"] == 2
    assert row["status"] == status
    if observed is None:
        row.update(status="ok", mode="density")
        _ux_probe.check_xy_count(row, 5555)
        assert row["count_status"] == "aggregate_only"


@pytest.mark.parametrize(
    "case",
    [
        "good",
        "crash",
        "partial",
        "stale",
        "render_incorrect",
        "settle_unstable",
        "exception",
        "arm_never_ready",
        "unknown",
    ],
)
def test_ladder_runs_remaining_sizes_and_rejects_missing_rows(tmp_path, case):
    root = Path(__file__).resolve().parents[1]
    script = Path("benchmarks/run_ux_suite.sh")
    (tmp_path / "benchmarks").mkdir()
    (tmp_path / ".venv/bin").mkdir(parents=True)
    (tmp_path / ".venv/bin/python").symlink_to(sys.executable)
    shutil.copyfile(root / script, tmp_path / script)
    (tmp_path / "benchmarks/bench_ux.py").write_text("""
import json
import sys
from pathlib import Path
def arg(flag):
    return sys.argv[sys.argv.index(flag)+1]
n = int(arg("--sizes"))
case = Path("case").read_text() if n == 10000 else "good"
if case == "crash":
    raise ModuleNotFoundError("simulated missing dependency")
rows = [{"arm":a, "n":n, "status":"ok"} for a in arg("--arms").split(",")]
if case == "partial":
    rows.pop()
if case not in ("good", "partial", "stale"):
    rows[0]["status"] = case
if case != "stale":
    Path(arg("--out")).write_text(json.dumps({"results":rows}))
""")
    (tmp_path / "case").write_text(case)
    out = tmp_path / "results"
    out.mkdir()
    (out / "ux-10k.json").write_text('{"results":[]}')
    result = subprocess.run(
        ["bash", str(script), str(out)], cwd=tmp_path, text=True, capture_output=True, timeout=30
    )
    assert (result.returncode == 0) == (case == "good"), result.stdout
    assert (out / "ux-100M.json").is_file()
    assert len(list(out.glob("ux-*.log"))) == 10
    if case == "crash":
        assert "simulated missing dependency" in (out / "ux-10k.log").read_text()
