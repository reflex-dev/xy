"""Serve actual XY clients and canonical kernel picks for PR 509 evidence."""

import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path.cwd() / "tests"))
import xy
from conftest import probe_document
from xy.channel import handle_message

t = np.arange(1_000_000, dtype=float)
rng = np.random.default_rng(7)
walks = [rng.standard_normal(len(t)).cumsum() for _ in range(2)]
charts = {
    "between": xy.line_chart(
        xy.line([0, 1, 2, 3, 4], [40, 72, 58, 90, 76], name="Alpha", color="#8055d9"),
        xy.line([0, 1, 2, 3, 4], [20, 45, 38, 62, 55], name="Beta", color="#159570"),
        xy.line([0, 1, 2, 3, 4], [60, 92, 78, 110, 98], name="Gamma", color="#2479c9"),
        xy.tooltip(mode="x", format={"x": ".0f", "y": ",.0f"}),
        xy.legend(),
        title="Shared-axis tooltip — pointer between samples",
        width=1100,
        height=560,
    ),
    "ramp": xy.line_chart(
        xy.line(t, 2 * t, name="ramp \u00d7 2", color="#8055d9"),
        xy.line(t, 3 * t, name="ramp \u00d7 3", color="#159570"),
        xy.tooltip(mode="x", format={"x": ",.0f", "y": ",.0f"}),
        xy.legend(),
        title="1,000,000 points per series — exact values near x = 580,000",
        width=1100,
        height=560,
    ),
    "dropout": xy.line_chart(
        xy.line(t, walks[0], name="Walk A", color="#8055d9"),
        xy.line(t, walks[1], name="Walk B", color="#159570"),
        xy.tooltip(mode="x", format={"x": ",.0f", "y": ",.3f"}),
        xy.legend(),
        title="Independent M4 samples — both series retained in the band",
        width=1100,
        height=560,
    ),
}
figs = {key: chart.figure() for key, chart in charts.items()}
for fig in figs.values():
    fig.build_payload()
docs = {}
for key, chart in charts.items():
    script = f"""<script>
window.__pending=[];window.__case={json.dumps(key)};
const v=window.__fcProbeView;
v.comm={{send:m=>{{if(m.type!=='pick')return;
 const p=fetch('/pick/{key}',{{method:'POST',body:JSON.stringify(m)}})
 .then(r=>r.json()).then(r=>v._onKernelMsg(r,[]));window.__pending.push(p);
}}}};
const marker=document.createElement('div');marker.id='pointer-proof';
marker.style.cssText='position:fixed;border:2px solid #d52e40;border-radius:50%;width:12px;height:12px;z-index:9999;pointer-events:none;display:none';
document.body.appendChild(marker);
window.addEventListener('mousemove',e=>{{marker.style.display='block';marker.style.left=(e.clientX-6)+'px';marker.style.top=(e.clientY-6)+'px';}});
</script>"""
    doc = probe_document(chart, script).replace("connect-src 'none'", "connect-src 'self'")
    doc = doc.replace(
        "<body>",
        '<body><div style="font:16px system-ui;padding:18px 24px 4px;color:#334155">PR #509 · Real Chromium capture · Red ring marks the actual pointer position</div>',
        1,
    )
    docs[key] = doc.encode()


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        key = self.path.strip("/")
        if key not in docs:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(docs[key])

    def do_POST(self):
        key = self.path.rsplit("/", 1)[-1]
        msg = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        reply = handle_message(figs[key], msg)[0]
        data = json.dumps(reply).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
Path("/tmp/xy-proof-port").write_text(str(server.server_port))
print("READY", server.server_port, flush=True)
server.serve_forever()
