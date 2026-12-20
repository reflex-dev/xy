"""Browser regressions for the remaining shared-tooltip review findings."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import numpy as np
import pytest

import xy
from conftest import probe_document, run_browser_probe
from xy.export import find_chromium


def probe(chart, body: str, tmp_path: Path):
    chromium = find_chromium()
    if not chromium:
        pytest.skip("Chromium unavailable")
    script = """<script>
(async () => { try {
const v = window.__fcProbeView; v._drawNow();
const result = await (async () => { BODY })();
document.body.setAttribute('data-review', JSON.stringify(result));
} catch (e) { document.body.setAttribute('data-review-error', String(e.stack || e)); } })();
</script>""".replace("BODY", body)
    return run_browser_probe(
        chromium,
        probe_document(chart, script),
        tmp_path / "review.html",
        "data-review",
        label="review regression",
    )


@pytest.mark.parametrize("kind", ["heatmap", "hist", "segments", "ribbon", "funnel"])
@pytest.mark.parametrize("mode", ["x", "y"])
def test_excluded_geometries_keep_ordinary_hover(kind, mode, tmp_path):
    marks = {
        "heatmap": lambda: xy.heatmap([[1, 2], [3, 4]]),
        "hist": lambda: xy.hist([0, 0.1, 0.2, 1, 1.2], bins=2),
        "segments": lambda: xy.segments([0], [0], [1], [1], width=8),
        "ribbon": lambda: xy.ribbon([0], [1], [0], [0.4], [0.2], [0.6]),
        "funnel": lambda: xy.funnel(["a", "b"], [2, 1]),
    }
    chart = xy.line_chart(
        marks[kind](),
        xy.line([0, 1], [0.9, 0.9]),
        xy.tooltip(mode=mode),
        xy.interaction_config(hover=True),
        width=640,
        height=360,
    )
    out = probe(
        chart,
        """
const rect = v.canvas.getBoundingClientRect();
let at;
for (let y = 4; y < v.plot.h && !at; y += 4) {
  for (let x = 4; x < v.plot.w; x += 4) {
    const h = v._pickAt(x,y) || v._hoverAt(x,y);
    if (h && h.trace === 0 && !v._bandEligible(h.g)) { at = [x,y]; break; }
  }
}
if (!at) throw Error('no excluded geometry found');
const e = {clientX:rect.left+at[0], clientY:rect.top+at[1]};
v.spec.tooltip.mode = 'nearest'; v._hover(e);
const nearest = v.tooltip.textContent;
v._hoverId=-1; v._hideTooltip(); v.spec.tooltip.mode=MODE;
const events=[]; document.addEventListener('xy:hover',e=>events.push(e.detail));
v._hover(e);
return {nearest, band:v.tooltip.textContent, shown:v.tooltip.style.display,
  targets:v._hoverTargets, trace:v._hoverTarget.trace,
  cursor:v._tooltipCursor?.style.display || 'none', points:events.at(-1)?.points.length};
""".replace("MODE", repr(mode)),
        tmp_path,
    )
    assert out["shown"] == "block" and out["band"] == out["nearest"]
    assert out["trace"] == 0 and out["points"] == 1
    assert out["targets"] is None and out["cursor"] == "none"


@pytest.mark.parametrize("time", [False, True])
def test_copied_field_uses_supplier_formats_and_axis(time, tmp_path):
    values = [dt.datetime(2026, 1, 1), dt.datetime(2026, 1, 2)] if time else [0.12, 0.14]
    data = {"x": [0, 1], "revenue": [1000, 2000], "margin": values}
    chart = xy.line_chart(
        xy.line("x", "revenue", data=data),
        xy.line("x", "margin", data=data),
        xy.tooltip(
            fields=["margin"], title="{margin}", format={} if time else {"revenue": "$,.0f"}
        ),
    )
    out = probe(
        chart,
        """
const g = v.gpuTraces[1];
v.axes.y.format = '%Y';
v.axes.y2 = {...v.axes.y, id:'y2', format:'%H:%M:%S'};
v.view.ranges.y2 = v.view.ranges.y;
g.yAxis='y2';
const row=v._localRow({trace:0,index:0,g:v.gpuTraces[0]});
return v._tooltipItems(row).map(i=>i.value);
""",
        tmp_path,
    )
    assert out == (["00:00:00", "00:00:00"] if time else ["0.12", "0.12"])


def test_duplicate_times_keep_millisecond_precision(tmp_path):
    start = dt.datetime(2026, 1, 1)
    times = [start + dt.timedelta(milliseconds=i) for i in [0, 0, 500, 500, 180000, 180000]]
    chart = xy.line_chart(xy.line(times, np.arange(6)), xy.tooltip(fields=["x"]))
    out = probe(
        chart,
        """
const g=v.gpuTraces[0];
return [0,1,2,3].map(index=>{
 const row=v._localRow({trace:0,index,g});
 return {resolution:v._tooltipTimeResolution({row,channel:'x'}), text:v._tooltipItems(row)[0].value};
});
""",
        tmp_path,
    )
    assert all(row["resolution"] == 500 for row in out)
    assert out[0]["text"] != out[2]["text"]
    assert ".500" in out[2]["text"]


def test_failed_resnap_never_sends_a_plain_m4_index(tmp_path):
    chart = xy.line_chart(xy.line([0, 1, 2], [1, 2, 3]), xy.tooltip(mode="x"))
    out = probe(
        chart,
        """
const g=v.gpuTraces[0]; g.tier='decimated';
const original=v._bandCandidate.bind(v); let calls=0;
v._bandCandidate=(...args)=> ++calls===1 ? original(...args) : null;
const sent=[];v.comm={send:m=>sent.push(m)};
const rect=v.canvas.getBoundingClientRect();
const [px,py]=v._projectDataPoint(g.xAxis,g.yAxis,1,2);
v._hover({clientX:rect.left+px-v.plot.x,clientY:rect.top+py-v.plot.y});
return {sent, rows:v._bandRows, calls};
""",
        tmp_path,
    )
    assert out["calls"] >= 2
    assert out["sent"] == [] and out["rows"] is None


def test_exact_decimated_reply_keeps_shared_fields(tmp_path):
    chart = xy.line_chart(xy.line([0, 1, 2], [1, 2, 3]), xy.tooltip(mode="x"))
    out = probe(
        chart,
        """
const g=v.gpuTraces[0];g.tier='decimated';
const sent=[];v.comm={send:m=>sent.push(m)};
const rect=v.canvas.getBoundingClientRect();
v._hover({clientX:rect.left+v.plot.w/2,clientY:rect.top+4});
v._bandRows[0].margin=0.12;
const m=sent.find(m=>m.type==='pick');
v._onKernelMsg({type:'pick_result',seq:m.seq,row:{trace:0,index:500000,x:1,y:2}},[]);
return v._bandRows[0];
""",
        tmp_path,
    )
    assert out["index"] == 500000 and out["margin"] == 0.12


def test_protocol_14_kernel_is_rejected_before_picking(tmp_path):
    chart = xy.line_chart(xy.line([0, 1], [1, 2]), xy.tooltip(mode="x"))
    out = probe(
        chart,
        """
const root=document.createElement('div');
try { xy.renderStandalone(root,{...v.spec,protocol:14},new ArrayBuffer(0)); }
catch(e) { return {error:e.message, text:root.textContent}; }
return {error:null};
""",
        tmp_path,
    )
    assert out["error"] == "protocol mismatch"
    assert "client speaks 15, kernel sent 14" in out["text"]


def test_own_geometry_probe_does_not_scan_line_points(tmp_path):
    chart = xy.chart(
        xy.heatmap([[1, 2], [3, 4]], x=[0, 1], y=[0, 1]),
        xy.line([0, 4, 8], [0, 4, 8]),
        xy.tooltip(mode="x"),
    )
    out = probe(
        chart,
        """
let lineScans=0;
const original=v._nearestCpuIndex.bind(v);
v._nearestCpuIndex=(g,x)=>{ if(g.trace.kind==='line')lineScans++;return original(g,x); };
const [px,py]=v._projectDataPoint('x','y',7,3);
v._ownHoverHitAt(px-v.plot.x,py-v.plot.y);
return {lineScans};
""",
        tmp_path,
    )
    assert out["lineScans"] == 0


@pytest.mark.parametrize("mode", ["x", "y"])
@pytest.mark.parametrize(
    "previous,width,center,visible", [(1.2, 0.1, 1.25, True), (0.1, 1.2, 1.4, False)]
)
def test_animated_bar_width_matches_presented_pixels(
    mode, previous, width, center, visible, tmp_path
):
    chart = xy.bar_chart(
        xy.bar([center], [2], width=width, color="#8055d9"),
        xy.x_axis(domain=(0, 1)),
        xy.y_axis(domain=(0, 3)),
        xy.tooltip(mode=mode),
        width=640,
        height=360,
    )
    body = """
const g=v.gpuTraces[0], b=g._cpuBar;
g._transitionPrevPosBuf=v._upload(b.pos);
g._transitionPrevValue1Buf=v._upload(b.value1);
const base=(g.value0Const-b.value1Meta.offset)*(b.value1Meta.scale||1);
g._transitionPrevValue0Buf=v._upload(new Float32Array([base]));
g._transitionPrevWidth=PREVIOUS;g._transitionPositionProgress=0.5;
v._drawNow();
const c=document.createElement('canvas');c.width=v.canvas.width;c.height=v.canvas.height;
const ctx=c.getContext('2d');ctx.drawImage(v.canvas,0,0);
const data=ctx.getImageData(0,0,c.width,c.height).data;
let pixels=0;
for(let i=0;i<data.length;i+=4)if(data[i+3]>0&&Math.abs(data[i]-128)<12&&Math.abs(data[i+1]-85)<12&&Math.abs(data[i+2]-217)<12)pixels++;
const rect=v.canvas.getBoundingClientRect();
const [,py]=v._projectDataPoint(g.xAxis,g.yAxis,0,2);
v._hover({clientX:rect.left+v.plot.w*0.98,clientY:rect.top+py-v.plot.y});
return {pixels,shown:v.tooltip.style.display==='block',targets:v._hoverTargets?.length||0};
""".replace("PREVIOUS", str(previous))
    out = probe(chart, body, tmp_path)
    assert (out["pixels"] > 0) == visible, out
    assert out["shown"] == visible, out
    assert out["targets"] == int(visible), out


@pytest.mark.parametrize("previous,width", [(0.2, 0.8), (0.8, 0.2)])
def test_animated_bar_hover_boundaries_match_pixel_edges(previous, width, tmp_path):
    chart = xy.bar_chart(
        xy.bar([0.5], [2], width=width, color="#8055d9"),
        xy.x_axis(domain=(0, 1)),
        xy.y_axis(domain=(0, 3)),
        xy.tooltip(mode="x"),
        width=640,
        height=360,
    )
    body = """
const g=v.gpuTraces[0], b=g._cpuBar;
g._transitionPrevPosBuf=v._upload(b.pos);
g._transitionPrevValue1Buf=v._upload(b.value1);
g._transitionPrevValue0Buf=v._upload(new Float32Array([0]));
g._transitionPrevWidth=PREVIOUS;g._transitionPositionProgress=0.5;
v._drawNow();
const c=document.createElement('canvas');c.width=v.canvas.width;c.height=v.canvas.height;
const ctx=c.getContext('2d');ctx.drawImage(v.canvas,0,0);
const data=ctx.getImageData(0,0,c.width,c.height).data;
let left=Infinity,right=-Infinity;
for(let i=0;i<data.length;i+=4) {
 if(data[i+3]>0&&Math.abs(data[i]-128)<12&&Math.abs(data[i+1]-85)<12&&Math.abs(data[i+2]-217)<12) {
  const x=(i/4)%c.width;left=Math.min(left,x);right=Math.max(right,x);
 }
}
const scale=v.canvas.getBoundingClientRect().width/c.width;
const rect=v.canvas.getBoundingClientRect();
const [,py]=v._projectDataPoint(g.xAxis,g.yAxis,0.5,1);
const hits=[];
for(const x of [left-2,left+2,right-2,right+2]) {
 const px=(x+0.5)*scale;
 const [dx,dy]=v._dataFromCanvas(px,py-v.plot.y,g.xAxis,g.yAxis);
 const band=v._bandCandidate(g,'x',dx);
 hits.push({hover:!!v._barHover(g,dx,dy),band:px>=band.lo&&px<=band.hi});
}
return {left,right,hits};
""".replace("PREVIOUS", str(previous))
    out = probe(chart, body, tmp_path)
    assert out["right"] > out["left"], out
    assert out["hits"] == [{"hover": hit, "band": hit} for hit in [False, True, True, False]], out


def test_bar_cursor_refreshes_after_width_animation_without_pointer_move(tmp_path):
    chart = xy.bar_chart(
        xy.bar([1.25], [2], width=0.1),
        xy.x_axis(domain=(0, 1)),
        xy.y_axis(domain=(0, 3)),
        xy.tooltip(mode="x"),
        width=640,
        height=360,
    )
    out = probe(
        chart,
        """
const g=v.gpuTraces[0], b=g._cpuBar;
g._transitionPrevPosBuf=v._upload(b.pos);
g._transitionPrevValue1Buf=v._upload(b.value1);
g._transitionPrevValue0Buf=v._upload(new Float32Array([0]));
g._transitionPrevWidth=1.2;g._transitionPositionProgress=0.5;
v._drawNow();
const rect=v.canvas.getBoundingClientRect();
const [,py]=v._projectDataPoint(g.xAxis,g.yAxis,0,2);
v._hover({clientX:rect.left+v.plot.w*0.98,clientY:rect.top+py-v.plot.y});
const during=v._tooltipCursor?.style.display;
g._transitionPositionProgress=1;
g._transitionPrevPosBuf=null;g._transitionPrevValue1Buf=null;g._transitionPrevValue0Buf=null;
v._drawNow();
return {during,after:v._tooltipCursor?.style.display};
""",
        tmp_path,
    )
    assert out == {"during": "block", "after": "none"}


def test_bar_cursor_clears_before_gl_resource_teardown(tmp_path):
    chart = xy.bar_chart(
        xy.bar([0.5], [2], width=0.6),
        xy.x_axis(domain=(0, 1)),
        xy.y_axis(domain=(0, 3)),
        xy.tooltip(mode="x"),
    )
    out = probe(
        chart,
        """
const rect=v.canvas.getBoundingClientRect();
const [px,py]=v._projectDataPoint('x','y',0.5,1);
v._hover({clientX:rect.left+px-v.plot.x,clientY:rect.top+py-v.plot.y});
const before=!!v._bandCursor;
const retained=v.gpuTraces[0];
v._destroyGlResources();
v._positionTooltipCursor();
return {before,cursor:v._bandCursor,targets:v._hoverTargets,cpu:retained._cpu,display:v._tooltipCursor.style.display};
""",
        tmp_path,
    )
    assert out == {"before": True, "cursor": None, "targets": None, "cpu": None, "display": "none"}
