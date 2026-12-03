# PR 509 tooltip proof

Captured in headless `/usr/bin/chromium` from the real XY client and live
Python `xy.channel.handle_message` replies. The red ring follows actual mouse
events; the chart, tooltip, cursor and dots are rendered by XY.

- `between.png`: pointer at x=1.72, band x=2, Alpha=58, Beta=38, Gamma=78.
- `ramp.png`: two 1M-point ramps, selected x=579982, values 1159964 and 1739946.
- `dropout.png`: two independent 1M-point random walks (seed 7), x=60287.
  Walk B's nearest retained sample was 0.556 CSS pixels from the anchor and
  the old 0.5px equality rule omitted it. Both canonical rows are now listed.

`metadata.json` records pointer positions, sampled hit indices, exact replies
and the code head. PNGs are unedited browser screenshots.

To reproduce, copy `evidence_serve.py` and `evidence_capture.mjs` from this
branch into a configured XY checkout at the `code_head` in `metadata.json`.
Run the following commands from that checkout:

```sh
node js/build.mjs
uv run --no-sync python evidence_serve.py
# In another shell in the same checkout:
node evidence_capture.mjs
```

The server writes its ephemeral loopback port to `/tmp/xy-proof-port`.
