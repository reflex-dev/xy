"""Check the mounted browser guide after real streaming updates."""

import base64
import json

import pytest

import xy
from xy.export import find_chromium
from xy.widget import bundled_js


def _stream(*, fixed=False, animated=False):
    parts = [
        xy.scatter([1, 2], [1, 2], color=[1, 2], color_domain=(1, 2) if fixed else None, size=19),
        xy.colorbar(title="Score", orientation="horizontal" if animated else "vertical"),
    ]
    if animated:
        parts.append(xy.animation(enabled=True, match="append", duration=40))
    fig = xy.chart(*parts, width=400, height=270).figure()
    spec, blob = fig.build_payload()
    message, buffers = fig.append(0, [3], [3], color=[100])
    return {
        "spec": spec,
        "blob": base64.b64encode(blob).decode(),
        "message": message,
        "buffers": [base64.b64encode(buf).decode() for buf in buffers],
    }


def document():
    scenarios = {
        "Automatic": _stream(),
        "Animated": _stream(animated=True),
        "Fixed": _stream(fixed=True),
    }
    return f"""<!DOCTYPE html><style>
    body {{margin:0; background:#edf2f5; font:16px system-ui; color:#17364b}}
    main {{display:flex; gap:12px; padding:12px; width:max-content}}
    section {{padding:14px; border-radius:8px; background:white}}
    </style><body><main></main><script>{bundled_js("standalone")}</script><script>
    const decode = b => Uint8Array.from(atob(b), c => c.charCodeAt(0));
    async function run() {{
      const result = {{}};
      for (const [name, data] of Object.entries({json.dumps(scenarios)})) {{
        const card = document.querySelector("main").appendChild(document.createElement("section"));
        card.appendChild(document.createElement("b")).textContent = name + " scale after appending 100";
        const el = card.appendChild(document.createElement("div"));
        const view = xy.renderStandalone(el, data.spec, decode(data.blob));
        view._onKernelMsg(data.message, data.buffers.map(decode));
        while (view._dataAnim || view._raf) await new Promise(requestAnimationFrame);
        const bars = el.querySelectorAll('[data-xy-slot="colorbar"]');
        const ticks = el.querySelectorAll('[data-xy-slot="colorbar_tick"]:not([hidden])');
        result[name] = {{
          count: bars.length, title: bars[0].title,
          max: Math.max(...Array.from(ticks, t => Number(t.textContent))),
        }};
      }}
      document.body.dataset.guides = JSON.stringify(result);
    }}
    run().catch(e => document.body.dataset.guidesError = e.stack || e.message);
    </script>"""


def test_live_colorbar(tmp_path):
    from conftest import run_browser_probe

    chrome = find_chromium()
    if chrome is None:
        pytest.skip("Chromium unavailable")
    guides = run_browser_probe(
        chrome, document(), tmp_path / "guides.html", "data-guides", label="colorbar"
    )
    for name, maximum in [("Automatic", 100), ("Animated", 100), ("Fixed", 2)]:
        assert guides[name] == {
            "count": 1,
            "title": f"Score: 1 \N{EN DASH} {maximum}",
            "max": maximum,
        }


if __name__ == "__main__":
    print(document())
