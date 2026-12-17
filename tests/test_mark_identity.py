"""Mark identity, links, accessible names, text columns and bar value labels.

spec/api/interaction.md §11 and the bar value-label contract in
spec/api/chart-kind-contract.md. Python-level tests pin the build contract
(payload shape, validation, exact-pick fields, static renders); the browser
probes drive the real render client headless — bars clicked and hovered
through a bridge to the same kernel dispatcher `reflex_xy` uses, links and
keyboard activation in a kernel-less standalone page. Browser probes skip
(never fail) without Chromium, like the repo's others.
"""

from __future__ import annotations

import json
import os
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from typing import Any

import numpy as np
import pytest

from conftest import probe_document, run_browser_probe

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "python"))

import xy  # noqa: E402
from xy.channel import ChannelCallbacks, handle_message  # noqa: E402
from xy.export import find_chromium  # noqa: E402

TEAMS = ["Alpha", "Bravo", "Charlie", "Delta"]
DATA: dict[str, list[Any]] = {
    "team": TEAMS,
    "wins": [12.0, 30.0, 7.0, 21.0],
    "team_id": ["t-a", "t-b", "t-c", "t-d"],
    "owner": ["Ann", "Bo", "Cy", "Di"],
    "url": ["https://example.com/a", "/teams/b", None, "#d"],
    "note": ["<b>bold</b>", "plain", "x & y", "<img src=x onerror=alert(1)>"],
}
WON = [5.0, 3.0, 0.0, 8.0]
LOST = [5.0, 1.0, 4.0, 2.0]
OPEN = [0.0, 6.0, 1.0, 10.0]


def _ranking(**bar_props: Any) -> xy.Chart:
    props: dict[str, Any] = {"orientation": "horizontal", "data": DATA}
    props.update(bar_props)
    return xy.bar_chart(xy.bar("team", "wins", **props))


def _payload(chart: xy.Chart) -> dict[str, Any]:
    return chart.figure().build_payload()[0]


# -- exact picks carry the mark identity ---------------------------------------


def test_pick_carries_key_series_and_event_fields() -> None:
    chart = _ranking(name="Wins", key="team_id", event_fields=["owner", "wins"])
    row = chart.figure().pick(0, 1)
    assert row is not None
    assert row["key"] == "t-b"
    assert row["series"] == "Wins"
    assert row["fields"] == {"owner": "Bo", "wins": 30.0}
    assert row["x"] == 30.0  # horizontal: the value rides x


def test_a_mark_without_identity_keeps_its_pick_shape() -> None:
    row = xy.bar_chart(xy.bar(TEAMS, DATA["wins"])).figure().pick(0, 2)
    assert row is not None
    assert {"key", "series", "fields"}.isdisjoint(row)


def test_stacked_segments_share_their_category_key_and_differ_by_series() -> None:
    chart = xy.bar_chart(
        xy.bar(
            TEAMS,
            [WON, LOST, OPEN],
            series=["Won", "Lost", "Open"],
            mode="normalized",
            orientation="horizontal",
            key=DATA["team_id"],
            # One id per segment: a 2-D field resolves per series.
            event_fields=["cell"],
            data={"cell": [[f"{s}-{t}" for t in TEAMS] for s in ("won", "lost", "open")]},
        )
    )
    fig = chart.figure()
    picks = [fig.pick(trace, 3) for trace in range(3)]
    assert [p["series"] for p in picks if p] == ["Won", "Lost", "Open"]
    assert {p["key"] for p in picks if p} == {"t-d"}
    assert [p["fields"]["cell"] for p in picks if p] == ["won-Delta", "lost-Delta", "open-Delta"]


def test_line_keys_follow_the_sorted_canonical_rows() -> None:
    chart = xy.line_chart(xy.line([3.0, 1.0, 2.0], [30.0, 10.0, 20.0], key=["c", "a", "b"]))
    fig = chart.figure()
    assert [fig.pick(0, i)["key"] for i in range(3)] == ["a", "b", "c"]


def test_keys_are_json_safe() -> None:
    keys = np.array([np.datetime64("2026-01-02"), np.datetime64("2026-01-03")])
    fig = xy.scatter_chart(xy.scatter([1.0, 2.0], [3.0, 4.0], key=keys)).figure()
    assert fig.pick(0, 0)["key"] == "2026-01-02"
    fig = xy.scatter_chart(xy.scatter([1.0, 2.0], [3.0, 4.0], key=np.array([7, 9]))).figure()
    assert fig.pick(0, 1)["key"] == 9 and type(fig.pick(0, 1)["key"]) is int


def test_click_dispatch_returns_identity_to_on_click() -> None:
    clicked: list[dict[str, Any]] = []
    chart = _ranking(key="team_id", event_fields=["owner"])
    fig = chart.figure()
    fig.build_payload()
    handle_message(
        fig,
        {"type": "click", "trace": 0, "index": 3},
        callbacks=ChannelCallbacks(on_click=clicked.append),
    )
    assert clicked[0]["key"] == "t-d" and clicked[0]["fields"] == {"owner": "Di"}


def test_arrow_table_key_preserves_row_identity() -> None:
    pa = pytest.importorskip("pyarrow")
    data = pa.table({"x": [1, 2], "y": [3, 4], "id": pa.chunked_array([[11], [22]])})
    fig = xy.scatter_chart(xy.scatter("x", "y", key="id", data=data)).figure()
    assert fig.pick(0, 1)["key"] == 22


def test_a_dropped_nan_segment_does_not_shift_later_keys() -> None:
    # NaN segments never reach a vertex buffer (§19): the shipped index of
    # Delta is 2, and its pick must still name Delta.
    chart = xy.bar_chart(xy.bar(TEAMS, [1.0, 2.0, float("nan"), 4.0], key=DATA["team_id"]))
    fig = chart.figure()
    assert fig.pick(0, 2)["key"] == "t-d"
    spec = fig.build_payload()[0]
    assert spec["traces"][0]["n_marks"] == 3
    assert fig.pick(0, 2)["key"] == "t-d"


# -- wire shape ----------------------------------------------------------------


def test_links_names_and_text_ship_only_when_set() -> None:
    plain = _payload(_ranking())["traces"][0]
    assert {"href", "href_target", "aria_label", "row_text"}.isdisjoint(plain)
    spec = _payload(
        xy.bar_chart(
            xy.bar(
                "team",
                "wins",
                data=DATA,
                href="url",
                href_target="_self",
                aria_label="owner",
                key="team_id",
                event_fields=["owner"],
            ),
            xy.tooltip(fields=["wins", "note"], footer="Open {owner}"),
        )
    )
    trace = spec["traces"][0]
    assert trace["href"] == ["https://example.com/a", "/teams/b", None, "#d"]
    assert trace["href_target"] == "_self"
    assert trace["aria_label"] == ["Ann", "Bo", "Cy", "Di"]
    # `note` and `owner` are unbound columns the tooltip names; `wins` is the
    # y channel and already reaches the tooltip through it.
    assert trace["row_text"] == {"note": DATA["note"], "owner": DATA["owner"]}
    assert spec["tooltip"]["footer"] == "Open {owner}"
    # Keys and event fields stay kernel-side.
    assert "Bo" not in json.dumps(
        {k: v for k, v in trace.items() if k != "aria_label" and k != "row_text"}
    )
    # Strings only: no JSON numbers ride these arrays (§29).
    for values in [trace["href"], trace["aria_label"], *trace["row_text"].values()]:
        assert all(v is None or isinstance(v, str) for v in values)


def test_numeric_tooltip_text_uses_the_tooltip_number_format() -> None:
    chart = xy.scatter_chart(
        xy.scatter("a", "b", data={"a": [1.0, 2.0], "b": [3.0, 4.0], "rev": [1234.5, 0.25]}),
        xy.tooltip(fields=["rev"], format={"rev": "$,.1f"}),
    )
    assert _payload(chart)["traces"][0]["row_text"] == {"rev": ["$1,234.5", "$0.2"]}


def test_existing_payloads_and_plans_are_unchanged() -> None:
    mark = xy.bar(TEAMS, DATA["wins"])
    assert not {"labels", "href", "aria_label", "event_fields"} & set(mark.props)


@pytest.mark.parametrize(
    "href",
    ["javascript:alert(1)", " JavaScript:alert(1)", "java\tscript:alert(1)", "data:text/html,x"],
)
def test_unsafe_links_are_refused(href: str) -> None:
    with pytest.raises(ValueError, match="scheme"):
        xy.bar_chart(xy.bar(["a"], [1.0], href=[href])).figure()


def test_link_and_row_validation() -> None:
    with pytest.raises(ValueError, match="href_target"):
        _ranking(href="url", href_target="_top").figure()
    with pytest.raises(ValueError, match="has 2 values"):
        xy.bar_chart(xy.bar(TEAMS, DATA["wins"], aria_label=["a", "b"])).figure()
    with pytest.raises(ValueError, match="not found"):
        _ranking(event_fields=["missing"]).figure()
    with pytest.raises(ValueError, match="list of column names"):
        _ranking(event_fields="owner").figure()
    with pytest.raises(ValueError, match="must be strings"):
        xy.bar_chart(xy.bar(["a"], [1.0], href=[3])).figure()


def test_horizontal_bar_tooltip_aliases_follow_the_drawn_axes() -> None:
    spec = _payload(
        xy.bar_chart(
            xy.bar("team", "wins", data=DATA, orientation="horizontal"), xy.tooltip(fields=["wins"])
        )
    )
    assert spec["tooltip"]["aliases"] == {"team": "y", "wins": "x"}


# -- bar value labels ------------------------------------------------------------


def _labels(chart: xy.Chart) -> list[dict[str, Any]]:
    return [a for a in _payload(chart).get("annotations", []) if a.get("kind") == "text"]


def test_value_labels_default_outside_for_a_ranking() -> None:
    chart = _ranking(labels=True)
    labels = _labels(chart)
    assert [a["text"] for a in labels] == ["12", "30", "7", "21"]
    assert {a["anchor"] for a in labels} == {"start"}
    assert all(a["dx"] > 0 for a in labels)
    assert all(a["owner"]["trace"] == 0 for a in labels)
    # Room for the outside labels past the longest bar.
    assert chart.figure().axis_options["x"]["margin"] == pytest.approx(0.12)


def test_an_explicit_value_axis_margin_wins() -> None:
    chart = xy.bar_chart(
        xy.bar("team", "wins", data=DATA, orientation="horizontal", labels=True),
        xy.x_axis(margin=0.3),
    )
    assert chart.figure().axis_options["x"]["margin"] == pytest.approx(0.3)


def test_stacked_labels_center_and_hide_small_segments() -> None:
    chart = xy.bar_chart(
        xy.bar(
            TEAMS,
            [WON, LOST, OPEN],
            series=["Won", "Lost", "Open"],
            mode="normalized",
            orientation="horizontal",
            labels=True,
            label_min_share=0.1,
        )
    )
    labels = _labels(chart)
    texts = [a["text"] for a in labels]
    # Series by series; zero segments draw nothing and get no label. Bravo's
    # Lost is exactly 10% and is kept; nothing here falls below the floor.
    assert texts == ["50%", "30%", "40%", "50%", "10%", "80%", "10%", "60%", "20%", "50%"]
    floor = xy.bar_chart(
        xy.bar(TEAMS, [WON, LOST, OPEN], mode="normalized", labels=True, label_min_share=0.15)
    )
    assert "10%" not in [a["text"] for a in _labels(floor)]
    assert {a["anchor"] for a in labels} == {"middle"}
    assert {a["style"]["vertical_align"] for a in labels} == {"center"}
    # Inside labels contrast with the fill.
    assert all(a["style"]["color"] for a in labels)
    chart = xy.bar_chart(
        xy.bar(TEAMS, [WON, LOST], mode="stacked", labels=True, label_min_share=0.45)
    )
    # Shares of each two-series stack: Bravo's Lost is 1 of 4, Delta's 2 of 10.
    assert [a["text"] for a in _labels(chart)] == ["5", "3", "8", "5", "4"]


@pytest.mark.parametrize(
    ("position", "anchor", "sign"),
    [("outside", "middle", -1), ("inside", "middle", 1), ("center", "middle", 0)],
)
def test_vertical_label_positions(position: str, anchor: str, sign: int) -> None:
    labels = _labels(
        xy.column_chart(xy.column(TEAMS, DATA["wins"], labels=",.0f", label_position=position))
    )
    assert {a["anchor"] for a in labels} == {anchor}
    assert all(np.sign(a["dy"]) == sign for a in labels)


def test_negative_bars_flip_their_outside_labels() -> None:
    labels = _labels(
        xy.bar_chart(xy.bar(["a", "b"], [3.0, -2.0], orientation="horizontal", labels=True))
    )
    assert [(a["anchor"], np.sign(a["dx"])) for a in labels] == [("start", 1), ("end", -1)]


def test_label_text_sources() -> None:
    assert [a["text"] for a in _labels(_ranking(labels="owner"))] == DATA["owner"]
    assert [a["text"] for a in _labels(_ranking(labels="$,.1f"))][:2] == ["$12.0", "$30.0"]
    assert [a["text"] for a in _labels(_ranking(labels=["w", "x", None, "z"]))] == ["w", "x", "z"]
    with pytest.raises(ValueError, match="neither a column"):
        _ranking(labels="wins per game").figure()
    with pytest.raises(ValueError, match="label_position"):
        _ranking(labels=True, label_position="top").figure()
    with pytest.raises(ValueError, match="label_min_share"):
        _ranking(labels=True, label_min_share=2).figure()
    with pytest.raises(ValueError, match="polar"):
        xy.polar_bar_chart(xy.bar(TEAMS, DATA["wins"], labels=True)).figure()


def test_value_labels_render_in_svg_and_native_png() -> None:
    labelled = _ranking(labels=True, label_color="#ff0000", label_size=14.0)
    svg = labelled.to_svg()
    for text in ("12", "30", "21"):
        assert re.search(rf">\s*{text}\s*<", svg), text
    plain_png = _ranking().to_png(scale=1.0)
    png = labelled.to_png(scale=1.0)
    assert png != plain_png

    from test_png_export import _decode_rgba  # noqa: PLC0415

    rgb = _decode_rgba(png)
    red = (rgb[..., 0] > 200) & (rgb[..., 1] < 60) & (rgb[..., 2] < 60)
    assert int(red.sum()) > 40, "label glyphs should paint the label color"


def test_facets_split_label_and_link_rows() -> None:
    data = {
        "g": ["a", "a", "b", "b"],
        "c": ["x", "y", "x", "y"],
        "v": [1.0, 2.0, 3.0, 4.0],
        "text": ["1", "2", "3", "4"],
        "url": ["/1", "/2", "/3", "/4"],
    }
    chart = xy.facet_chart(xy.bar("c", "v", labels="text", href="url"), data=data, by="g")
    figures = chart.figure().figures
    texts = sorted(a["text"] for f in figures for a in f.build_payload()[0].get("annotations", []))
    assert texts == ["1", "2", "3", "4"]
    hrefs = sorted(h for f in figures for t in f.build_payload()[0]["traces"] for h in t["href"])
    assert hrefs == ["/1", "/2", "/3", "/4"]
    # Raw per-row arrays cannot be split across panels: columns are required.
    with pytest.raises(ValueError, match="cannot split raw bar href"):
        xy.facet_chart(xy.bar("c", "v", href=["/1", "/2", "/3", "/4"]), data=data, by="g").figure()


# -- browser: bars clicked and hovered through a real kernel ---------------------

_BRIDGE_PROBE = r"""
<script>
(async () => {
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  try {
    const v = window.__fcProbeView;
    for (let i = 0; i < 200 && !(v.gpuTraces[0] && v.gpuTraces[0]._cpu); i++) await sleep(25);
    v._drawNow();
    const pending = [];
    v.comm = { send: (m) => {
      pending.push(fetch("ENDPOINT", { method: "POST", body: JSON.stringify(m) })
        .then((r) => r.json()).then((r) => { if (r) v._onKernelMsg(r, []); }));
    } };
    const clicks = [];
    document.addEventListener("xy:click", (e) => clicks.push({ trace: e.detail.trace, index: e.detail.index }));
    const rect = v.canvas.getBoundingClientRect();
    const results = [];
    for (const t of TARGETS) {
      const [cx, cy] = v._projectDataPoint("x", "y", t.x, t.y);
      const clientX = rect.left + cx - v.plot.x;
      const clientY = rect.top + cy - v.plot.y;
      v.canvas.dispatchEvent(new PointerEvent("pointermove", { clientX, clientY, bubbles: true }));
      v._hover({ clientX, clientY });
      await Promise.all(pending.splice(0));
      const tip = v.tooltip.style.display === "block" ? v.tooltip.textContent : null;
      v.canvas.dispatchEvent(new MouseEvent("click", { clientX, clientY, bubbles: true }));
      await Promise.all(pending.splice(0));
      results.push({ tip, hoverKey: v._lastRow && v._lastRow.key });
    }
    document.body.setAttribute("data-xy-bars", JSON.stringify({ results, clicks }));
  } catch (e) {
    document.body.setAttribute("data-xy-bars-error", String(e.stack || e));
  }
})();
</script>
"""


def _chromium_or_skip(reason: str) -> str:
    """A chromium path; skip without one, unless CI requires the browser."""
    chromium = find_chromium()
    if not chromium:
        if os.environ.get("XY_REQUIRE_BROWSER"):
            pytest.fail(f"XY_REQUIRE_BROWSER is set but {reason}")
        pytest.skip(reason)
    return chromium


def _run_bridge(
    chart: xy.Chart, targets: list[dict[str, float]], tmp_path: Path
) -> tuple[dict, list, list]:
    chromium = _chromium_or_skip("no chromium available for the bar click probe")
    fig = chart.figure()
    fig.build_payload()
    clicked: list[dict[str, Any]] = []
    hovered: list[dict[str, Any]] = []
    callbacks = ChannelCallbacks(on_click=clicked.append, on_hover=hovered.append)

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            message = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            reply = handle_message(fig, message, callbacks=callbacks)
            body = json.dumps(reply[0] if reply else None).encode()
            self.send_response(200)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    probe = _BRIDGE_PROBE.replace("ENDPOINT", f"http://127.0.0.1:{server.server_port}/").replace(
        "TARGETS", json.dumps(targets)
    )
    try:
        payload = run_browser_probe(
            chromium,
            probe_document(chart, probe).replace(
                "connect-src 'none'", "connect-src http://127.0.0.1:*"
            ),
            tmp_path / "bars.html",
            "data-xy-bars",
            label="bar click bridge",
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
    return payload, clicked, hovered


def _identity(rows: list[dict[str, Any]]) -> list[tuple[Any, Any]]:
    return [(row.get("series"), row.get("key")) for row in rows]


@pytest.mark.parametrize("orientation", ["vertical", "horizontal"])
def test_browser_bars_click_and_hover_through_the_kernel(orientation: str, tmp_path: Path) -> None:
    chart = xy.bar_chart(
        xy.bar(
            "team",
            "wins",
            data=DATA,
            name="Wins",
            orientation=orientation,
            key="team_id",
            event_fields=["owner"],
        ),
        xy.interaction_config(hover=True, click=True),
        width=520,
        height=320,
    )
    # Bar centres in data space: categories sit at 0..n-1.
    targets = [
        {"x": i, "y": DATA["wins"][i] / 2}
        if orientation == "vertical"
        else {"x": DATA["wins"][i] / 2, "y": i}
        for i in (1, 3)
    ]
    payload, clicked, hovered = _run_bridge(chart, targets, tmp_path)
    assert _identity(clicked) == [("Wins", "t-b"), ("Wins", "t-d")]
    assert [row["fields"] for row in clicked] == [{"owner": "Bo"}, {"owner": "Di"}]
    assert _identity(hovered) == [("Wins", "t-b"), ("Wins", "t-d")]
    assert [r["hoverKey"] for r in payload["results"]] == ["t-b", "t-d"]
    assert payload["clicks"] == [{"trace": 0, "index": 1}, {"trace": 0, "index": 3}]


@pytest.mark.parametrize("mode", ["stacked", "normalized"])
def test_browser_stacked_horizontal_segments_click_through_the_kernel(
    mode: str, tmp_path: Path
) -> None:
    chart = xy.bar_chart(
        xy.bar(
            TEAMS,
            [WON, LOST, OPEN],
            series=["Won", "Lost", "Open"],
            mode=mode,
            orientation="horizontal",
            key=DATA["team_id"],
            labels=True,
            label_min_share=0.1,
        ),
        xy.interaction_config(hover=True, click=True),
        width=520,
        height=320,
    )
    totals = [w + lo + op for w, lo, op in zip(WON, LOST, OPEN, strict=True)]

    def mid(series: list[float], below: list[list[float]], i: int) -> float:
        base = sum(s[i] for s in below)
        value = base + series[i] / 2
        return value / totals[i] if mode == "normalized" else value

    targets = [
        {"x": mid(WON, [], 0), "y": 0},  # Alpha · Won
        {"x": mid(LOST, [WON], 1), "y": 1},  # Bravo · Lost
        {"x": mid(OPEN, [WON, LOST], 3), "y": 3},  # Delta · Open
    ]
    _payload_out, clicked, hovered = _run_bridge(chart, targets, tmp_path)
    expected = [("Won", "t-a"), ("Lost", "t-b"), ("Open", "t-d")]
    assert _identity(clicked) == expected
    assert _identity(hovered) == expected


# -- browser: links, keyboard activation and accessible names, no kernel --------

_LINK_PROBE = r"""
<script>
(async () => {
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  try {
    const v = window.__fcProbeView;
    for (let i = 0; i < 200 && !(v.gpuTraces[0] && v.gpuTraces[0]._cpu); i++) await sleep(25);
    v._drawNow();
    const opened = [];
    window.open = (...args) => { opened.push(args); return null; };
    const clicks = [];
    document.addEventListener("xy:click", (e) => clicks.push(e.detail.index));
    const rect = v.canvas.getBoundingClientRect();
    const at = (x, y) => {
      const [cx, cy] = v._projectDataPoint("x", "y", x, y);
      return { clientX: rect.left + cx - v.plot.x, clientY: rect.top + cy - v.plot.y };
    };
    const out = {};
    // Pointer: Bravo's bar links to /teams/b; Charlie has no link.
    const bravo = at(DATA_WINS[1] / 2, 1);
    v._hover(bravo);
    out.linkCursor = v.canvas.hasAttribute("data-xy-link");
    v.canvas.dispatchEvent(new MouseEvent("click", { ...bravo, bubbles: true }));
    const charlie = at(DATA_WINS[2] / 2, 2);
    v._hover(charlie);
    out.plainCursor = v.canvas.hasAttribute("data-xy-link");
    v.canvas.dispatchEvent(new MouseEvent("click", { ...charlie, bubbles: true }));
    out.afterPointer = opened.slice();
    // Keyboard: the walk reaches bars, announces the accessible name, and
    // Enter follows the link (Space too).
    v.canvas.focus();
    const key = (k) => v.canvas.dispatchEvent(new KeyboardEvent("keydown", { key: k, bubbles: true }));
    key("Home");
    out.first = v.a11yLive.textContent;
    key("Enter");
    key("ArrowRight");
    out.second = v.a11yLive.textContent;
    key(" ");
    key("ArrowRight");
    out.third = v.a11yLive.textContent;
    key("Enter");  // Charlie: no link, click switch off -> nothing
    out.opened = opened;
    out.clicks = clicks;
    // An edited export cannot smuggle a script URL past the client check.
    v.gpuTraces[0].trace.href[0] = "java\tscript:alert(1)";
    key("Home");
    key("Enter");
    out.openedAfterTamper = opened.length;
    document.body.setAttribute("data-xy-links", JSON.stringify(out));
  } catch (e) {
    document.body.setAttribute("data-xy-links-error", String(e.stack || e));
  }
})();
</script>
"""


def _link_chart(**extra: Any) -> xy.Chart:
    return xy.bar_chart(
        xy.bar(
            "team",
            "wins",
            data=DATA,
            orientation="horizontal",
            href="url",
            aria_label=[f"{t}: {int(w)} wins" for t, w in zip(TEAMS, DATA["wins"], strict=True)],
        ),
        *extra.pop("children", ()),
        width=520,
        height=320,
        **extra,
    )


def test_browser_links_open_from_pointer_and_keyboard_without_a_kernel(tmp_path: Path) -> None:
    chromium = _chromium_or_skip("no chromium available for the link probe")
    probe = _LINK_PROBE.replace("DATA_WINS", json.dumps(DATA["wins"]))
    out = run_browser_probe(
        chromium,
        probe_document(_link_chart(), probe),
        tmp_path / "links.html",
        "data-xy-links",
        label="mark links",
    )
    new_tab = ["_blank", "noopener,noreferrer"]
    assert out["linkCursor"] is True and out["plainCursor"] is False
    # The click switch is off: links still open, no xy:click is dispatched.
    assert out["afterPointer"] == [["/teams/b", *new_tab]]
    assert out["clicks"] == []
    assert out["first"] == "Bar 1 of 4. Alpha: 12 wins. Link"
    assert out["second"] == "Bar 2 of 4. Bravo: 30 wins. Link"
    assert out["third"] == "Bar 3 of 4. Charlie: 7 wins"
    assert out["opened"] == [
        ["/teams/b", *new_tab],
        ["https://example.com/a", *new_tab],
        ["/teams/b", *new_tab],
    ]
    assert out["openedAfterTamper"] == 3


def test_browser_enter_fires_click_and_follows_the_link(tmp_path: Path) -> None:
    chromium = _chromium_or_skip("no chromium available for the activation probe")
    probe = _LINK_PROBE.replace("DATA_WINS", json.dumps(DATA["wins"]))
    out = run_browser_probe(
        chromium,
        probe_document(_link_chart(children=(xy.interaction_config(click=True),)), probe),
        tmp_path / "activate.html",
        "data-xy-links",
        label="keyboard activation",
    )
    # Pointer clicks on Bravo and Charlie, then Enter, Space and Enter on the
    # first three bars: every activation is an xy:click; links also open.
    # The last Enter (after the tamper) is still a click; only its link is refused.
    assert out["clicks"] == [1, 2, 0, 1, 2, 0]
    assert [args[0] for args in out["opened"]] == ["/teams/b", "https://example.com/a", "/teams/b"]


_TOOLTIP_PROBE = r"""
<script>
(async () => {
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  try {
    const v = window.__fcProbeView;
    for (let i = 0; i < 200 && !(v.gpuTraces[0] && v.gpuTraces[0]._cpu); i++) await sleep(25);
    v._drawNow();
    const rect = v.canvas.getBoundingClientRect();
    const [cx, cy] = v._projectDataPoint("x", "y", 0, 6);
    v._hover({ clientX: rect.left + cx - v.plot.x, clientY: rect.top + cy - v.plot.y });
    const values = [...v.tooltip.querySelectorAll('[data-xy-slot="tooltip_value"]')].map((e) => e.textContent);
    const footer = v.tooltip.querySelector('[data-xy-slot="tooltip_footer"]');
    document.body.setAttribute("data-xy-tip", JSON.stringify({
      values,
      footer: footer && footer.textContent,
      markup: v.tooltip.querySelectorAll("b, img").length,
    }));
  } catch (e) {
    document.body.setAttribute("data-xy-tip-error", String(e.stack || e));
  }
})();
</script>
"""


def test_browser_tooltip_shows_unbound_text_columns_and_a_footer(tmp_path: Path) -> None:
    chromium = _chromium_or_skip("no chromium available for the tooltip probe")
    chart = xy.bar_chart(
        xy.bar("team", "wins", data=DATA),
        xy.tooltip(fields=["wins", "owner", "note"], footer="Click to open {team}"),
        width=520,
        height=320,
    )
    out = run_browser_probe(
        chromium,
        probe_document(chart, _TOOLTIP_PROBE),
        tmp_path / "tip.html",
        "data-xy-tip",
        label="tooltip text columns",
    )
    assert out["values"] == ["12", "Ann", "<b>bold</b>"]
    assert out["footer"] == "Click to open Alpha"
    assert out["markup"] == 0, "row text must be inserted as text, never parsed"


# -- review follow-ups -----------------------------------------------------------


def test_value_labels_bind_to_the_bars_secondary_axis() -> None:
    chart = xy.bar_chart(
        xy.line([0.0, 1.0], [0.0, 1.0]),
        xy.bar(["a", "b"], [500.0, 250.0], y_axis="y2", labels=True),
        xy.y_axis(domain=(0.0, 1.0)),
        xy.y_axis(id="y2", domain=(0.0, 1000.0), side="right"),
        width=400,
        height=300,
    )
    labels = _labels(chart)
    assert {(a.get("x_axis"), a.get("y_axis")) for a in labels} == {(None, "y2")}
    # Primary-axis labels stay byte-identical: no axis keys at all.
    assert not {"x_axis", "y_axis"} & set(_labels(_ranking(labels=True))[0])
    # Projected through y2 the labels land inside the plot; through y they
    # would sit hundreds of plot-heights above it.
    svg = chart.to_svg()
    ys = [float(m) for m in re.findall(r'<tspan[^>]*\by="([0-9.\-]+)"[^>]*>(?:500|250)<', svg)]
    assert len(ys) == 2 and all(0.0 < y < 300.0 for y in ys), ys


def test_center_labels_sit_at_the_scale_midpoint_on_a_log_axis() -> None:
    chart = xy.column_chart(
        xy.column(["a"], [99.0], base=1.0, labels=True, label_position="center"),
        xy.y_axis(type_="log"),
    )
    assert _labels(chart)[0]["y"] == pytest.approx(10.0)


def test_polar_line_keys_keep_the_authored_order() -> None:
    chart = xy.polar_chart(xy.line([350.0, 10.0], [1.0, 2.0], key=["end", "start"]))
    fig = chart.figure()
    assert [fig.pick(0, i)["key"] for i in range(2)] == ["end", "start"]


def test_nanosecond_datetime_keys_are_iso_strings() -> None:
    keys = np.array(["2026-01-02T03:04:05", "2026-01-03"], dtype="datetime64[ns]")
    fig = xy.scatter_chart(xy.scatter([1.0, 2.0], [3.0, 4.0], key=keys)).figure()
    assert fig.pick(0, 0)["key"].startswith("2026-01-02T03:04:05")


def test_heatmap_picks_carry_the_series_name() -> None:
    fig = xy.heatmap_chart(xy.heatmap([[1.0, 2.0], [3.0, 4.0]], name="grid")).figure()
    assert fig.pick(0, 1)["series"] == "grid"


def test_append_pads_row_metadata_for_new_rows() -> None:
    chart = xy.scatter_chart(
        xy.scatter(
            [1.0, float("nan")],
            [3.0, 4.0],
            href=["/a", "/b"],
            aria_label=["A", "B"],
            key=["a", "b"],
        )
    )
    fig = chart.figure()
    fig.build_payload()
    message, _buffers = fig.append(0, [3.0], [5.0])
    trace = message["spec"]["traces"][0]
    assert trace["href"] == ["/a", None]  # row 1 is NaN and is not shipped
    assert trace["aria_label"] == ["A", None]
    assert fig.pick(0, 1)["key"] is None


def test_drilled_points_ship_their_links_and_names() -> None:
    from xy.config import SCATTER_DENSITY_THRESHOLD  # noqa: PLC0415

    n = SCATTER_DENSITY_THRESHOLD + 50_000
    rng = np.random.default_rng(3)
    x, y = rng.uniform(0, 100, n), rng.uniform(0, 100, n)
    hrefs = [f"/p/{i}" for i in range(n)]
    fig = xy.scatter_chart(xy.scatter(x, y, href=hrefs, density=True)).figure()
    fig.build_payload()
    update, _ = fig.density_view(0, 40.0, 41.0, 40.0, 41.0, 512, 384)
    drilled = update["traces"][0]
    assert drilled["mode"] == "points"
    shipped = [int(h.rsplit("/", 1)[1]) for h in drilled["href"]]
    assert len(shipped) == drilled["x"]["len"]
    # Each shipped link belongs to the point at the same position: its
    # canonical row lies inside the (padded) drilled window.
    (lo_x, hi_x), (lo_y, hi_y) = drilled["x_range"], drilled["y_range"]
    assert all(lo_x <= x[i] <= hi_x and lo_y <= y[i] <= hi_y for i in shipped)


def test_label_formats_are_not_plan_columns() -> None:
    pytest.importorskip("reflex")
    from reflex_xy.plan import build_plan  # noqa: PLC0415

    plan = build_plan("bar_chart", (xy.bar("team", "wins", labels=".0%"),), {})
    assert ".0%" not in plan.columns
    plan = build_plan("bar_chart", (xy.bar("team", "wins", labels="owner"),), {})
    assert "owner" in plan.columns


def test_tooltip_text_skips_line_marks_and_row_bookkeeping_names() -> None:
    data = {"x": [1.0, 2.0], "y": [3.0, 4.0], "note": ["a", "b"], "index": ["i", "j"]}
    line = xy.line_chart(xy.line("x", "y", data=data), xy.tooltip(fields=["note"]))
    assert "row_text" not in _payload(line)["traces"][0]
    scatter = xy.scatter_chart(
        xy.scatter("x", "y", data=data), xy.tooltip(fields=["note", "index"])
    )
    assert _payload(scatter)["traces"][0]["row_text"] == {"note": ["a", "b"]}


_HIDDEN_TIP_PROBE = r"""
<script>
(async () => {
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  try {
    const v = window.__fcProbeView;
    for (let i = 0; i < 200 && !(v.gpuTraces[0] && v.gpuTraces[0]._cpu); i++) await sleep(25);
    v._drawNow();
    v.canvas.focus();
    v.canvas.dispatchEvent(new KeyboardEvent("keydown", { key: "Home", bubbles: true }));
    const announced = v.a11yLive.textContent;
    v._drawNow();
    document.body.setAttribute("data-xy-hidden", JSON.stringify({
      announced, shown: v.tooltip.style.display,
    }));
  } catch (e) {
    document.body.setAttribute("data-xy-hidden-error", String(e.stack || e));
  }
})();
</script>
"""


def test_browser_hidden_tooltip_still_announces_mark_names(tmp_path: Path) -> None:
    chromium = _chromium_or_skip("no chromium available for the hidden tooltip probe")
    out = run_browser_probe(
        chromium,
        probe_document(_link_chart(children=(xy.tooltip(show=False),)), _HIDDEN_TIP_PROBE),
        tmp_path / "hidden.html",
        "data-xy-hidden",
        label="hidden tooltip announcements",
    )
    assert out["announced"] == "Bar 1 of 4. Alpha: 12 wins. Link"
    assert out["shown"] == "none"


def test_tooltip_text_skips_columns_another_layer_plots() -> None:
    data = {"c": ["a", "b"], "bar_v": [1.0, 2.0], "dot_v": [3.0, 4.0], "note": ["x", "y"]}
    chart = xy.chart(
        xy.bar(x="c", y="bar_v", data=data),
        xy.scatter(x="c", y="dot_v", data=data),
        xy.tooltip(fields=["c", "bar_v", "dot_v", "note"]),
    )
    traces = _payload(chart)["traces"]
    # `dot_v` belongs to the scatter's hover, `bar_v` to the bar's; only the
    # column no layer plots rides along as text.
    assert [t.get("row_text") for t in traces] == [{"note": ["x", "y"]}, {"note": ["x", "y"]}]


def test_identity_names_never_ship_as_tooltip_text() -> None:
    # `series`, `key` and `fields` are what the exact pick attaches; shipping
    # a same-named column would change the readout once the kernel replies.
    data = {"c": ["a", "b"], "v": [1.0, 2.0], "series": ["s1", "s2"], "note": ["x", "y"]}
    chart = xy.chart(
        xy.bar(x="c", y="v", data=data, name="named"),
        xy.tooltip(fields=["series", "key", "fields", "note"]),
    )
    assert _payload(chart)["traces"][0]["row_text"] == {"note": ["x", "y"]}


def test_a_literal_color_or_contour_z_does_not_hide_another_layers_text() -> None:
    data = {"c": ["a", "b"], "v": [1.0, 2.0], "red": ["warm", "cold"]}
    chart = xy.chart(
        xy.scatter(x="c", y="v", data=data),
        xy.scatter(x="c", y="v", data=data, color="red"),
        xy.tooltip(fields=["red"]),
    )
    texts = [t.get("row_text") for t in _payload(chart)["traces"]]
    assert texts == [{"red": ["warm", "cold"]}, {"red": ["warm", "cold"]}]


def test_malformed_per_series_labels_are_rejected() -> None:
    with pytest.raises(ValueError, match="one per series"):
        xy.bar_chart(
            xy.bar(
                ["p", "q"], [[1.0, 2.0], [3.0, 4.0]], series=["s", "t"], labels=[["A", "B"], ["C"]]
            )
        ).figure()


def test_zero_width_bars_get_no_value_label() -> None:
    chart = xy.bar_chart(xy.bar(["a", "b"], [5.0, 6.0], width=[0.0, 0.5], labels=True))
    texts = [
        a["text"] for a in _payload(chart).get("annotations", []) if a.get("owner") is not None
    ]
    assert texts == ["6"]


def test_line_keys_follow_the_millisecond_sort_the_geometry_uses() -> None:
    # Two instants inside one millisecond, in reverse nanosecond order: the
    # geometry ties them (stable), so the keys must keep input order too.
    x = np.array(
        ["2024-01-01T00:00:00.000000900", "2024-01-01T00:00:00.000000100"], "datetime64[ns]"
    )
    fig = xy.line_chart(xy.line(x, [1.0, 2.0], key=["first", "second"])).figure()
    assert fig.traces[0].row_keys == ["first", "second"]
    assert list(fig.traces[0].y.values) == [1.0, 2.0]


def test_append_extends_row_metadata_in_place() -> None:
    chart = xy.scatter_chart(xy.scatter([0.0, 1.0], [0.0, 1.0], key=["a", "b"], href=["/a", "/b"]))
    fig = chart.figure()
    fig.build_payload()
    trace = fig.traces[0]
    keys, hrefs = trace.row_keys, trace.hrefs
    fig.append(trace.id, [2.0], [2.0])
    assert trace.row_keys is keys and keys == ["a", "b", None]
    assert trace.hrefs is hrefs and hrefs == ["/a", "/b", None]


_RECT_BAR_PROBE = r"""
<script>
(async () => {
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  try {
    const v = window.__fcProbeView;
    for (let i = 0; i < 200 && !(v.gpuTraces[0] && v.gpuTraces[0]._cpuRect); i++) await sleep(25);
    v._drawNow();
    const opened = [];
    window.open = (...args) => { opened.push(args); return null; };
    const clicks = [];
    document.addEventListener("xy:click", (e) => clicks.push(
      [e.detail.index, Number.isFinite(e.detail.x), Number.isFinite(e.detail.y)]));
    v.canvas.focus();
    const key = (k) => v.canvas.dispatchEvent(new KeyboardEvent("keydown", { key: k, bubbles: true }));
    const out = { rect: !!v.gpuTraces[0]._cpuRect, compact: !!v.gpuTraces[0].trace.bar };
    key("Home");
    out.first = v.a11yLive.textContent;
    key("ArrowRight");
    out.second = v.a11yLive.textContent;
    key("Enter");
    out.clicks = clicks;
    out.opened = opened.map((args) => args[0]);
    document.body.setAttribute("data-xy-rect", JSON.stringify(out));
  } catch (e) {
    document.body.setAttribute("data-xy-rect-error", String(e.stack || e));
  }
})();
</script>
"""


def test_browser_keyboard_walks_full_rectangle_bars(tmp_path: Path) -> None:
    chromium = _chromium_or_skip("no chromium available for the rectangle bar probe")
    chart = xy.bar_chart(
        xy.bar(
            ["A", "B"],
            [3.0, 5.0],
            width=[0.4, 0.8],
            href=["/a", "/b"],
            aria_label=["Alpha bar", "Bravo bar"],
        ),
        xy.interaction_config(click=True),
        width=480,
        height=300,
    )
    out = run_browser_probe(
        chromium,
        probe_document(chart, _RECT_BAR_PROBE),
        tmp_path / "rect.html",
        "data-xy-rect",
        label="rectangle bar keyboard walk",
    )
    # Unequal widths ship full rectangles, not compact bars.
    assert out["rect"] and not out["compact"]
    assert "Alpha bar" in out["first"] and "Bravo bar" in out["second"]
    # Enter fires a click with data-space coordinates and follows the link.
    assert out["clicks"] == [[1, True, True]]
    assert out["opened"] == ["/b"]


_SECONDARY_AXIS_CLICK_PROBE = r"""
<script>
(async () => {
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  try {
    const v = window.__fcProbeView;
    for (let i = 0; i < 200 && !(v.gpuTraces[1] && v.gpuTraces[1]._cpu); i++) await sleep(25);
    v._drawNow();
    const clicks = [];
    document.addEventListener("xy:click", (e) => clicks.push([e.detail.trace, e.detail.y]));
    v.canvas.focus();
    const key = (k) => v.canvas.dispatchEvent(new KeyboardEvent("keydown", { key: k, bubbles: true }));
    key("End");  // the last walkable row: the y2 bar
    key("Enter");
    document.body.setAttribute("data-xy-y2", JSON.stringify({ clicks }));
  } catch (e) {
    document.body.setAttribute("data-xy-y2-error", String(e.stack || e));
  }
})();
</script>
"""


def test_browser_keyboard_click_reports_the_marks_own_axis(tmp_path: Path) -> None:
    chromium = _chromium_or_skip("no chromium available for the secondary axis probe")
    chart = xy.chart(
        xy.scatter([0.0, 1.0], [0.0, 1.0]),
        xy.bar(["a"], [500.0], y_axis="y2"),
        xy.y_axis(domain=(0.0, 1.0)),
        xy.y_axis(id="y2", domain=(0.0, 1000.0), side="right"),
        xy.interaction_config(click=True),
        width=480,
        height=300,
    )
    out = run_browser_probe(
        chromium,
        probe_document(chart, _SECONDARY_AXIS_CLICK_PROBE),
        tmp_path / "y2.html",
        "data-xy-y2",
        label="secondary axis keyboard click",
    )
    [(trace, y)] = out["clicks"]
    assert trace == 1
    # The bar's tip on y2 (500), not that screen point read on y (0.5).
    assert y == pytest.approx(500.0, rel=0.02)


def test_malformed_per_series_labels_are_rejected_for_any_sequence_type() -> None:
    from collections import deque

    with pytest.raises(ValueError, match="one per series"):
        xy.bar_chart(
            xy.bar(
                ["p", "q"],
                [[1.0, 2.0], [3.0, 4.0]],
                series=["s", "t"],
                labels=[deque(["A", "B"]), deque(["C"])],
            )
        ).figure()


_OFFSCREEN_CLICK_PROBE = r"""
<script>
(async () => {
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  try {
    const v = window.__fcProbeView;
    for (let i = 0; i < 200 && !(v.gpuTraces[0] && v.gpuTraces[0]._cpu); i++) await sleep(25);
    v._drawNow();
    const clicks = [];
    document.addEventListener("xy:click", (e) => clicks.push([e.detail.index, e.detail.x, e.detail.y]));
    v.canvas.focus();
    const key = (k) => v.canvas.dispatchEvent(new KeyboardEvent("keydown", { key: k, bubbles: true }));
    key("End");  // the row at x=10, outside the 0-5 view
    key("Enter");
    document.body.setAttribute("data-xy-off", JSON.stringify({ clicks }));
  } catch (e) {
    document.body.setAttribute("data-xy-off-error", String(e.stack || e));
  }
})();
</script>
"""


def test_browser_keyboard_click_keeps_an_offscreen_rows_coordinates(tmp_path: Path) -> None:
    chromium = _chromium_or_skip("no chromium available for the offscreen click probe")
    chart = xy.scatter_chart(
        xy.scatter([1.0, 2.0, 10.0], [1.0, 2.0, 3.0]),
        xy.x_axis(domain=(0.0, 5.0)),
        xy.y_axis(domain=(0.0, 5.0)),
        xy.interaction_config(click=True),
        width=480,
        height=300,
    )
    out = run_browser_probe(
        chromium,
        probe_document(chart, _OFFSCREEN_CLICK_PROBE),
        tmp_path / "offscreen.html",
        "data-xy-off",
        label="offscreen keyboard click",
    )
    # The focused row's own data point, not the clamped canvas edge (x=5).
    [(index, x, y)] = out["clicks"]
    assert index == 2
    assert (x, y) == (pytest.approx(10.0), pytest.approx(3.0))


def test_line_keys_follow_python_datetime_x() -> None:
    import datetime as dt

    x = [dt.datetime(2026, 1, 2), dt.datetime(2026, 1, 1)]
    fig = xy.line_chart(xy.line(x, [2.0, 1.0], key=["b", "a"])).figure()
    # Geometry sorts January 1 first; its key must come with it.
    assert list(fig.traces[0].y.values) == [1.0, 2.0]
    assert fig.traces[0].row_keys == ["a", "b"]


def test_line_keys_follow_category_order_for_object_numbers() -> None:
    # An object array of numbers is categorical on the axis (first-seen
    # order, no sort), so the keys must stay in input order too.
    x = np.array([2, 1], dtype=object)
    fig = xy.line_chart(xy.line(x, [20.0, 10.0], key=["two", "one"])).figure()
    assert list(fig.traces[0].y.values) == [20.0, 10.0]
    assert fig.traces[0].row_keys == ["two", "one"]


def test_line_keys_use_normalized_labels_against_a_seeded_category_order() -> None:
    # The bar seeds the axis order "2", "1"; the line's object values 1 and 2
    # normalize to those labels, so geometry sorts the line to x=2, x=1 and
    # the keys must move with it.
    chart = xy.chart(
        xy.bar(["2", "1"], [1.0, 1.0]),
        xy.line(np.array([1, 2], dtype=object), [10.0, 20.0], key=["one", "two"]),
    )
    line = chart.figure().traces[1]
    assert list(line.y.values) == [20.0, 10.0]
    assert line.row_keys == ["two", "one"]


def test_line_keys_follow_a_sort_over_repeated_object_categories() -> None:
    # Labels "2", "1", "2" put rows 0 and 2 in lane 0 ahead of row 1.
    x = np.array([2, 1, 2], dtype=object)
    fig = xy.line_chart(xy.line(x, [20.0, 10.0, 21.0], key=["two-a", "one", "two-b"])).figure()
    assert list(fig.traces[0].y.values) == [20.0, 21.0, 10.0]
    assert fig.traces[0].row_keys == ["two-a", "two-b", "one"]
