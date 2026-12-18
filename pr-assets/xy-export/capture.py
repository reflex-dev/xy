"""Run with each checkout's Python from that checkout, using before or after."""

import base64
import json
import subprocess
import sys
from pathlib import Path

import xy

out = Path(__file__).resolve().parent
sys.path.insert(0, str(out.parents[1] / "tests"))
from test_toolbar_downloads import run  # noqa: E402

side = sys.argv[1]
log_cells = sys.argv[2:] == ["log"]
assert side in ("before", "after")
downloads = run()
if log_cells:
    filename = f"log-{side}.png"
    text = "\n".join(downloads[k]["content"] for k in ("log_count", "log_mean"))
else:
    filename = f"csv-{side}.png"
    chart = xy.facet_chart(
        xy.scatter("x", "y", size=24, color="#be3520", opacity=1),
        by="group",
        cols=3,
        width=240,
        height=200,
        data={"x": [1, 1, 1], "y": [2, 2, 2], "group": ["A", "B", "C"]},
    )
    (out / f"facets-{side}.png").write_bytes(chart.to_png(scale=1))
    (out / f"toolbar-{side}.png").write_bytes(base64.b64decode(downloads["size250"]["png"]))
    text = "\n".join(downloads[k]["content"] for k in ("hexbin", "ribbon", "segments", "funnel"))
subprocess.run(
    [
        "node",
        "-e",
        """
const {chromium}=require('playwright');
const [text, path]=JSON.parse(require('fs').readFileSync(0, 'utf8'));
(async()=>{
  const browser=await chromium.launch({executablePath:chromium.executablePath()});
  try {
    const page=await browser.newPage({viewport:{width:830,height:420}});
    await page.setContent('<style>body{margin:0}pre{margin:0;padding:14px;color:#17272f;background:#f4f7fa;font:15px/22px monospace}</style><pre></pre>');
    await page.locator('pre').evaluate((el,content)=>el.textContent=content,text);
    await page.locator('pre').screenshot({path});
  } finally { await browser.close() }
})();
""",
    ],
    input=json.dumps([text, str(out / filename)]),
    text=True,
    check=True,
)
