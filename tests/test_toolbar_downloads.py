"""Use XY's toolbar to download small charts, then inspect the files Chromium saved."""

import base64
import csv
import json
import os
import subprocess
from io import StringIO

import pytest

import xy
from conftest import _playwright_node
from xy.export import find_chromium

JS = """
const data=JSON.parse(require('fs').readFileSync(0,'utf-8'));
(async()=>{
 const browser=await require("playwright").chromium.launch({executablePath:process.env.XY_TEST_BROWSER,args:["--enable-unsafe-swiftshader"]});
 try{
  const results={};
  for(const [kind,[s,b,format]] of Object.entries(data)){
   const page=await browser.newPage({acceptDownloads:true,deviceScaleFactor:1});
   page.setDefaultTimeout(15000);
   await page.setContent('<div id="root" style="width:800px;height:500px"></div>');
   await page.addScriptTag({path:"python/xy/static/standalone.js"});
   await page.evaluate(([s,b])=>{
    const v=window.xy.renderStandalone(document.getElementById("root"),s,Uint8Array.from(atob(b),c=>c.charCodeAt(0)));
    v._drawNow();
   },[s,b]);
   await page.locator('[data-xy-modebar-export-trigger]').click();
   const downloaded=page.waitForEvent("download");
   await page.locator('[data-xy-modebar-export-item="'+format+'"]').click();
   const file=await downloaded;
   const contents=require("fs").readFileSync(await file.path());
   results[kind]={name:file.suggestedFilename(),marks:s.traces.map(t=>t.n_marks),
      png:format === "png" ? contents.toString("base64") : undefined,content:format==='png'?[contents.readUInt32BE(16),contents.readUInt32BE(20)]:contents.toString()};
   await page.close();
  }
  console.log(JSON.stringify(results));
 }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
"""


def run():
    node, error = _playwright_node()
    browser = find_chromium()
    if not browser or not node:
        if os.environ.get("XY_REQUIRE_BROWSER"):
            pytest.fail(error or "Missing Chromium")
        pytest.skip(error or "Missing Chromium")
    x, y = [1, 10, 100], [10, 20, 30]
    items = dict(
        scatter=xy.scatter(x, y, name='Series "1", XY'),
        hexbin=xy.hexbin(x, y, gridsize=4, mincnt=1),
        linear_count=xy.hexbin([0, 1, 1, 2, 2, 2, 2], [0, 1, 1, 2, 2, 2, 2], gridsize=8, mincnt=1),
        linear_mean=xy.hexbin([0, 1, 2], [0, 1, 2], C=[-1e10, 1, 1e10], gridsize=8, mincnt=1),
        log_count=xy.hexbin([0, 0, 1], [0, 0, 1], gridsize=4, bins="log", mincnt=1),
        log_mean=xy.hexbin(
            [0, 0, 1], [0, 0, 1], C=[0.25, 0.5, 3.75], gridsize=4, bins="log", mincnt=1
        ),
        ribbon=xy.ribbon(x, y, x, y, [3, 13, 23], [5, 15, 25]),
        segments=xy.segments([1], [10], [4], [80]),
        funnel=xy.funnel(["A", "B", "C"], [100, 50, 10]),
        heatmap=xy.heatmap([[1, 2], [3, 4]]),
    )
    jobs = {}
    for name, mark in items.items():
        spec, blob = xy.chart(mark).figure().build_payload()
        jobs[name] = [spec, base64.b64encode(blob).decode(), "csv"]
    for width, height in [(500, 300), (250, 150)]:
        cfg = xy.export_config(
            width=width, height=height, scale=1, filename="measurements", background="#ffffff"
        )
        chart = xy.chart(xy.scatter(x, y, size=16), cfg, width=500, height=300)
        spec, blob = chart.figure().build_payload()
        jobs[f"size{width}"] = [spec, base64.b64encode(blob).decode(), "png"]
    return json.loads(
        subprocess.check_output(
            [node, "-e", JS],
            env={**os.environ, "XY_TEST_BROWSER": browser},
            input=json.dumps(jobs),
            text=True,
            timeout=60,
        )
    )


@pytest.fixture(scope="module")
def files():
    return run()


def rows(files, kind):
    return list(csv.DictReader(StringIO(files[kind]["content"])))


@pytest.mark.parametrize("kind", ["scatter", "heatmap", "hexbin", "ribbon"])
def test_export_csv_includes_each_direct_mark(files, kind):
    item = files[kind]
    assert sum(item["marks"]) > 0
    assert len(rows(files, kind)) == sum(item["marks"]), item


def test_scatter_keeps_values_and_escaped_name(files):
    data = rows(files, "scatter")
    assert [float(r["y"]) for r in data] == [10, 20, 30]
    assert data[0]["name"] == 'Series "1", XY'


def test_segment_export_has_real_endpoints(files):
    row = rows(files, "segments")[0]
    assert [row[k] for k in ("x0", "y0", "x1", "y1")] == ["1", "10", "4", "80"], row


def test_funnel_csv_has_stage_values(files):
    data = rows(files, "funnel")
    expected = [100, 50, 10]
    assert any(
        all(r[k] for r in data) and [float(r[k]) for r in data] == expected
        for k in ("value", "x", "y")
    ), data


@pytest.mark.parametrize("width", [500, 250])
def test_download_size_matches_config(files, width):
    item = files[f"size{width}"]
    assert item["name"] == "measurements.png"
    assert item["content"] == [width, width * 3 // 5], item


def test_mark_specific_data_survives_csv(files):
    cells = rows(files, "hexbin")
    assert [float(r["value"]) for r in cells] == pytest.approx([1] * 3)
    assert [row["stage"] for row in rows(files, "funnel")] == ["A", "B", "C"]
    flows = rows(files, "ribbon")
    assert [float(r["target_y1"]) for r in flows] == [5, 15, 25]
    assert [float(r["target_y0"]) for r in flows] == [3, 13, 23]


@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        ("linear_count", [1, 2, 4]),
        ("linear_mean", [-1e10, 1, 1e10]),
        ("log_count", [1, 2]),
        ("log_mean", [0.375, 3.75]),
    ],
)
def test_hexbin_colors_do_not_change_csv_values(files, kind, expected):
    assert sorted(float(row["value"]) for row in rows(files, kind)) == expected


@pytest.mark.parametrize("bins", ["count", "log"])
def test_hexbin_split_keeps_full_precision_reductions(bins):
    import struct

    mark = xy.hexbin([0, 1], [0, 1], C=[1e-120, 2.123456789012345], gridsize=4, bins=bins, mincnt=1)
    spec, buffers = xy.chart(mark).figure().build_payload_split()
    column = spec["columns"][spec["traces"][0]["hexbin_values"]]
    assert sorted(struct.unpack("<dd", buffers[column["buf"]])) == [1e-120, 2.123456789012345]


def test_linear_hexbin_counts_fit_three_float32_values_per_cell():
    x = [0, 1, 1, 2, 2, 2, 2]
    chart = xy.chart(xy.hexbin(x, x, gridsize=8, mincnt=1))
    spec, blob = chart.figure().build_payload()
    assert len(blob) == 12 * spec["traces"][0]["n_marks"]
