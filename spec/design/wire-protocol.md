# Wire protocol — client ↔ Python

Status: **shipped**. This document specifies the message catalog dispatched by
`xy.channel.handle_message` (`python/xy/channel.py`) and consumed by
`js/src/54_kernel.ts`, plus the first-paint buffer layouts and the version
handshake. The transport envelopes that carry these messages are separate:
the anywidget comm (`python/xy/widget.py`), the `/_xy` socket.io namespace
([reflex-integration.md](reflex-integration.md) §2), and the `XYBF` binary
frame (`python/xy/_framing.py`, versioned in §7 below).

The catalog does not vary by transport: where a host sends a given message, it
has the shape specified here, byte for byte. What varies is *which* messages a
host sends — the Reflex wrapper resolves `view_change` in the browser and never
emits it (§2).

## 1. Dispatch contract

`handle_message(fig, content, buffers=None, callbacks=ChannelCallbacks())`
returns either `None` or `(message, buffers)`, where `buffers` is a list of
binary attachments the reply's spec entries index into by position.

- Non-dict `content`, an unknown or non-string `type`, a missing required
  field, or a value that fails coercion returns `None`. Coercion failure
  includes the oversized-integer case: JSON admits an integer literal of any
  length, and `float()` on one past the f64 ceiling raises `OverflowError`
  rather than `ValueError`, so every `float()`-coerced field — window
  bounds, `px`/`w`/`h`, view ranges, polygon points — rejects it like any
  other bad value. The integer fields (`trace`, `index`, `drill_seq`, legend
  `category`) go through `operator.index` instead, which has no ceiling; an
  oversized one fails the range check that follows — an unknown trace or
  category drops the message, an out-of-range row or drill seq answers
  `row: null` like any other out-of-range index. Client-supplied
  data never raises; exceptions from *user callbacks*
  do propagate. A dropped
  message mutates nothing: `type` is checked before any other field is read,
  and every kind validates its whole payload before touching drill
  bookkeeping, the view-state cache, or legend predicates
  (`tests/test_channel_malformed_messages.py` fuzzes this).
- Replies are return values, not sends. Python-side callbacks therefore fire
  before the reply leaves the process.
- The `buffers` argument is accepted and unused: no inbound message carries
  binary payloads today. It exists so the length-prefixed framing path can
  pass attachments through without a signature break.
- `append` is not a request kind — it is a server push (§4).

`ChannelCallbacks` carries seven optional hooks: `on_hover`, `on_click`,
`on_brush`, `on_select`, `on_view_change`, `on_animation_start`, and
`on_animation_end`. A host with none still gets every wire reply.

## 2. Requests (client → Python)

Every request is a dict with a `type`. Coordinate fields are JSON numbers in
**data space**, not pixels.

| `type` | Fields | Reply |
| --- | --- | --- |
| `view` | `x0`, `x1`, `px?`, `seq?` | `tier_update`, or nothing |
| `density_view` | `trace`, `x0`, `x1`, `y0`, `y1`, `w?`, `h?`, `seq?` | `density_update`, or nothing |
| `pick` | `trace`, `index`, `drill_seq?`, `along?`, `value?`, `seq?`, `silent?` | `pick_result` |
| `click` | `trace`, `index`, `drill_seq?` | none (`on_click`) |
| `view_change` | `ranges`, `source?`, `axes?`, `phase?`, `interaction_id?` (legacy `x0`/`x1`/`y0`/`y1` accepted) | none (`on_view_change`) |
| `select` | `x0`, `x1`, `y0`, `y1` | `selection` |
| `select_polygon` | `points` | `selection` |
| `select_clear` | — | `selection` (empty) |
| `animation_start` | `phase` | none (`on_animation_start`) |
| `animation_end` | `phase`, `cancelled?` | none (`on_animation_end`) |

**`view`** — sent by `_scheduleViewRequest` when the chart holds any trace at
`tier === "decimated"` and a pan/zoom crossed what the shipped decimation can
serve. `x0`/`x1` are coerced with `float()` and must satisfy `x1 > x0`; `px`
defaults to `2048` and the client passes the rounded plot width. Only `line`
and `area` traces above `DECIMATION_THRESHOLD` are re-decimated; if that
produces no traces, there is no reply at all (silence, not an empty message).

**`density_view`** — one request per density-tier trace, each naming its
`trace` id. `w` defaults to `512`, `h` to `384`; the client sends the rounded
plot width and height. A trace that is not in density mode yields
`{"traces": []}`, which is dropped rather than sent. Not every view change
produces a request: a view fully contained in an exact shipped window — the
live drill's, or a retired cached point window the client promotes back — is
elided client-side (`reduction: "none"` means the subset already holds every
point of any contained view; LOD doc §5 T12/T13). The elision ends, and one
request goes out purely to re-center the §16 f32 offset encoding, once the
view span drops below 1/256 of the drilled window's span on either axis.
A request within half an output texel per edge of the trace's last sent
request (same screen size) is also suppressed (T13): if that request was
already answered there is nothing to refresh (replies are deterministic for
unchanged data; data changes rebuild the GPU trace and reset the memo), and
if it is still in flight the trace keeps waiting on the original request's
`seq`, whose reply is then accepted per-trace instead of dying to the global
seq race. More fundamentally, the aggregate tier never refines (LOD doc T13,
revised): a `density_view` goes out only when the estimated in-view count —
the smallest cached window containing the view, area-scaled, seeded by the
first payload's recorded count — sits within the points band
(`LOD_DIRECT_POINT_BUDGET × LOD_POINTS_REQUEST_BAND`). Outside that band the
covering texture stands, however blurry; traces with no recorded counts
always request.

Window bounds pass through `lod.normalize_window`, which rejects non-finite
values, spans below the smallest normal double (`sys.float_info.min`), and
spans that overflow to infinity between two finite bounds (`-1.7e308` to
`1.7e308`): every consumer divides by the span — the drill ladder's level,
the grid's cell width, the client's data→clip map. Some subnormal spans
still have a finite reciprocal (`1e-308` does) and some do not (`5e-324`
overflows), so the guard rejects the whole class rather than the overflow
case alone: every accepted span is then a *normal* double, an invariant
each downstream quotient can rely on. Such a request is dropped with no
drill-state change.
A normal span that still out-resolves the power-of-two ladder
(`lod.aligned_window`: the extent-to-span quotient overflows, or a block
would fall below an ulp) drills the raw view window instead of a padded one.

**`pick`** — `trace` and `index` pass through `_integer_id`. `index` is a
*shipped-vertex* index, translated kernel-side to a canonical row when the
shipped copy dropped non-finite rows. `drill_seq`, when present, is the drill
subset version the client picked against; a non-current seq translates
through the kernel's bounded subset history when it is still remembered (the
client may be drawing a retired cached point window, LOD doc T13) and
resolves to `row: null` otherwise — never to a row in a dead index space.
`index` must also name a readable row. Binned aggregates (histogram, hexbin)
are bounded by their bin rows — `n_points` there is the sample count, which
may exceed or fall short of the row count and bounds nothing — grid marks by
their cells, and every other kind by the smaller of `n_points` and its
readout columns (an errorbar advertises its points over three segment
endpoints each). An index past the bound resolves to `row: null` rather than
an exception; should a lookup still raise `IndexError`, the dispatcher
answers with the same `row: null` reply (carrying `seq`) so the client clears
its hover row, while `TypeError`/`ValueError` coercion failures stay silent.

For a decimated line/area band (`spec/api/interaction.md` §7.3), optional `along: "x"|"y"` and
finite numeric `value` select the nearest canonical point along the bound
axis in axis-scale space. `index` remains the local sampled hit identity and
is not dereferenced; `row.index` is canonical and may differ. This avoids
view-dependent M4 indices and lets independently sampled series join. Other
marks reject this coordinate query with `row: null`; malformed inputs never
raise. The default index-based request remains unchanged.

`silent: true` (exactly `true`) answers the pick but skips `on_hover`: a band
picks every row it shows and lets only its primary row (the first, as in
`xy:hover`) reach the callback, so `on_hover` fires once per band.

**`click`** — same fields and same `fig.pick` resolution as `pick`, minus
`seq`; it fires `on_click` and returns nothing.

**`view_change`** — a per-axis `ranges` map (`{axisId: [lo, hi]}`) plus a
`source` string (default `"view"`, stringified kernel-side), the changed `axes`,
a `phase` (default `"end"`), and an `interaction_id`; a legacy `{x0, x1, y0, y1}`
message with no `ranges` is still accepted and normalized kernel-side. Entries
whose axis id the figure does not declare are discarded before anything else
is read — they name nothing the cache holds, so their shape neither validates
nor invalidates the event (the declared entries beside them still commit).
Each remaining range is coerced with `float()`, must be finite, and is
stored ascending — a flipped pair is reordered, a zero-span pair rejects the
whole event — so the cache holds only what `Figure.state_patch_message`
accepts and `view_state()` output always feeds back into a state patch
(view-state.md §5.1); the ascending-storage normalization is the cache's own
rule, where a state patch is asked for finite, non-zero pairs only. There is
no `view_change` interaction flag: the client sends `phase: "end"` events
unconditionally (rAF-coalesced — one message per gesture; they feed the
kernel's `view_state()` cache, view-state.md §5.1) and streams `"update"`
phases only when an `on_view_change` listener exists. The kernel folds every
well-formed event into the figure's durable-state cache before the callback
gate. This is the one request
type a host may withhold: on the Reflex host it never reaches the kernel,
because `XYChart.jsx` intercepts the outgoing message and invokes the
`on_view_change` prop directly
(`python/reflex_xy/assets/XYChart.jsx`) — that namespace
registers no Python-side view callback.

**`select`** — box select. Edges are ordered by `lod.normalize_window` with
`require_area=False`, so a flipped or zero-area drag is still well-formed.

**`select_polygon`** — `points` is a sequence of at least two-element
sequences; each is coerced to `[float, float]` for the `on_brush` payload.

**`select_clear`** — no fields. Fires `on_select` with an empty `Selection`
and replies with the empty selection message.

**`animation_start` / `animation_end`** — browser lifecycle notifications,
not per-frame updates. `phase` is `enter` or `update`; an interrupted update
sets `cancelled: true` on its end message. Hosts invoke the corresponding
callback when present and otherwise return silently.

`px`, `w`, and `h` are untrusted: they pass through `lod.screen_shape`, which
rejects non-finite values and clamps to `[16, MAX_SCREEN_DIM]`.

## 3. Replies (Python → client)

**`tier_update`** — `{type, seq, traces}` plus one f32 buffer per column ref.
Each entry is `{id, x, y, base?}`, where each column ref is
`{buf, len, offset, scale}`: `buf` indexes the attachment list, and the client
recovers data space as `value * scale + offset`. The `x` offset re-centers on
the requested window midpoint so f32 precision follows the viewport — except
on log-family axes (log, symlog), where every geometry offset is pinned to
0.0: the shader transforms *after* decoding, and relative f32 precision is
what survives a log-family transform (dossier §16). The client drops the
message unless `msg.seq === this.seq`.

**`density_update`** — `{type, seq, traces}`. Each entry carries a `mode` that
states which representation this view resolved to:

- `mode: "density"` — `{id, mode, tier, visible, reduction, binning, density}`.
  `density` is `{buf, w, h, max, enc: "log-u8", x_range, y_range}` plus, for
  channel-bearing traces, `rgba` (a `w*h*4` straight-alpha RGBA8 plane: each
  occupied cell's alpha-weighted **mean point color**, averaged in linear
  light, plus the cell's mean point alpha) with `color_agg: "mean"` recording
  the aggregation (LOD doc §2); constant-color traces ship `color` (the
  constant) instead and no color plane — the mean of a constant IS the
  constant, so the client tints the count texture. Count always rides `buf`
  as log-u8 and drives only the drawn **alpha**; renderers must never
  colormap counts when either color source is present. Interactive replies
  ship **no `sample`** (#225): the only retained point-sample overlay is the
  first-payload one, and the client draws it solely below the T9
  resolvable-count gate (a client still accepts a legacy reply-borne `sample`
  and gates it the same way). `binning` is `"exact"` or
  `"pyramid-L<level>"`. Pyramid-served grids are **clamped to source
  resolution** — never more cells per axis than the finest level resolves
  under the window (a full-screen grid of upsampled cells is the same
  picture at several times the bytes; the client's texture filtering does
  the upscale). Exact and spatial grids are true full-detail bins at screen
  resolution. `visible` — the window's point count — is the fact the
  client's points-band gate scales to decide whether any later view is
  worth a request at all (LOD doc T13). `x_range`/`y_range` are raw data endpoints, but the
  grid's cells are **uniform in the axis's scale coordinates** (identical to
  raw on a linear axis): on a log/symlog axis the kernel bins transformed
  values so every cell covers the same strip of screen, and renderers
  interpolate cell edges between the *transformed* endpoints (dossier §28).
  The raw-space tile pyramid cannot compose such a grid, so nonlinear-axis
  traces always report `binning: "exact"`.
- `mode: "points"` — the deep-zoom drill:
  `{id, mode, tier: "direct", visible, reduction: "none", x_range, y_range,
  x, y, color, size, density_val, lod_blend, drill_seq, style}`.
  `x_range`/`y_range` are the window these points cover — usually a padded
  ALIGNED superset of the requested view (LOD doc T13; the raw view window on
  nonlinear axes or when no padding fits the budget) — and the client falls
  back to the density overview the moment the view leaves it. `visible`
  counts the points of the SHIPPED window; `lod_blend` stays keyed on the
  requested view's own count. `density_val` (per-point local log-density) and
  `lod_blend` drive the intensity-only handoff: hue is continuous by
  construction because the aggregate surface wears the mean point color, so
  no `density_colormap` field rides this message (clients ignore one if
  present).

  Channel encodings on this (and the sampled-overlay) live wire: `x`/`y` are
  offset-encoded f32 (position precision is load-bearing, dossier §16), but
  every unit-scalar channel — continuous `color` and `size` (LUT/ramp
  coordinates), `density_val` (the handoff weight) — ships quantized to
  **u8** with a `dtype: "u8"` marker (absent means f32; the client accepts
  both), and categorical color ships u8 codes. The quantization is safe precisely because these values are
  never read back into displayed numbers on a live path: hover/pick answers
  come from the kernel's canonical columns (`pick_result` above). The *build*
  payload keeps continuous channels as unit f32 — the client retains those
  columns CPU-side and denormalizes them for tooltip readouts, where 8-bit
  steps would surface as wrong digits (`channels.ship_channels`). A
  continuous color spec may additionally carry `label` — the declarative
  column name behind the encoding (`ColorChannel.label`, attached by
  `Chart.figure()` when `color=` was a column-name string) — which legend
  chrome uses to title gradient rows for unnamed traces; with neither a
  trace name nor a `label` the encoding renders no legend row at all
  (interaction spec §9).

**`legend_toggle`** — `{type, trace, category?, hidden}`, client → kernel,
fire-and-forget (no reply, no seq). Records the §34 legend-toggle predicate
on the trace (`hidden` retires the whole trace; `category` excludes one
categorical code). Re-aggregation rides the next `density_view` request:
a masked reply's `binning` gains a `-masked` suffix and the trace entry
carries `filter: {hidden_categories: [...]}` — the filter state it was
computed under (§37 filter_hash-lite) — which the client compares against
its own current set, dropping stale-predicate replies (interaction spec
§10). So that category rows exist to click at all, a categorical
density-tier first-paint entry carries a **slim** `color` spec —
`{mode: "categorical", categories, palette}`, no per-point `buf` (the codes
aggregated into the mean-color plane) — which legend chrome consumes and
every buffer consumer ignores (they all guard on `buf`). Continuous density
entries ship no `color` spec, deliberately: a gradient row on an aggregated
surface would claim color == density.

The client enforces `msg.seq` only when it is present, and additionally
accepts `msg.trace` and `msg.stale` for pending-request bookkeeping — no
current kernel path emits either field.

**`pick_result`** — `{type, seq, row}`. `row` is `null` when the index is out
of range (past the readable rows, §2 `pick`) or `drill_seq` was stale; the
reply ships regardless so the client clears its hover state. A point row is
`{trace, index, x, y, x_kind, y_kind}` plus `color_value` or `color_category`
and `size_value` when those channels exist. A heatmap row is
`{trace, index, row, col}` plus `color_value` when the cell is finite. Picks
use their own client-side sequence (`_pickSeq`), not the view `seq` — sharing
one counter let a hover invalidate an in-flight `tier_update`.

`x`/`y` are raw axis coordinates from the conventional center/value columns
(orientation-aware for bars: band center on the position axis, value end on
the value axis). The client maps a category axis's code to its label before
rendering or re-anchoring — the exact reply must land as an invisible
refinement of the instant local readout, never a visible rewrite (a category
code replacing its label, or a finite code dragging the tooltip anchor away
from the cursor). A reply naming a trace the client no longer holds (dropped
by a data update while the pick was in flight) has no mapping source and
describes a mark that no longer exists; the client treats it as a miss and
hides the tooltip.

**`selection`** — `{type, traces, total}` plus one u32 buffer per trace. Each
entry is `{id, count, buf, drill_seq}`. Masks speak **shipped-vertex
positions** (`fig.to_shipped_indices`), so `count` is the wire mask length,
while `total` sums the canonical index counts; Python callbacks receive a
`Selection` over canonical rows. `on_brush` fires before the masks are
assembled and `on_select` after — that order is the invariant. An empty
`traces` list means "clear", and carries no buffers.

## 4. Server push

**`append`** — `{type: "append", affected: [trace_id], spec}` with
split-layout buffers, one per column, exactly like first paint (§5). The spec
additionally carries `append: {seq, affected}` — a monotonic apply signal, so
a host whose transport is the payload itself can detect the refresh without a
message envelope. The kernel re-emits a complete fresh payload rather
than a delta, because every tier's payload is screen-bounded by construction.
Without animation, the client swaps `spec` and the retained payload together
and updates only the GPU traces named in `affected` — in place when it can,
rebuilt otherwise:

- **Tail-only fast path.** A direct scatter/line whose encoding is unchanged
  between the previous and the fresh spec — same per-column
  `offset`/`scale`/`dtype`, same channel shapes (a continuous color/size
  domain that expanded fails this on purpose: its shipped values are
  normalized over the domain), same style, no transition keys, no
  `curve: "smooth"`/`step` vertex expansion — extends its existing GPU
  buffers with a tail-only `bufferSubData`. The device pixel ratio must also
  be unchanged since the trace was built: the interleaved style buffer bakes
  `stroke_width` in device pixels, and `_resize` moves `dpr` on browser zoom
  *without* rebuilding traces, so appending across that change would leave
  the prefix at one scale and the tail at another. Buffer *objects* are retained
  (VAO attachments stay valid); data stores grow with doubling capacity,
  mirroring `Column.append` kernel-side, so a steady stream costs O(rows
  appended) GPU upload per tick instead of O(N). The client derives
  prefix-compatibility entirely from the two specs (no extra wire fields);
  the kernel makes it *hold* in the common case by keeping each column's
  encode offset sticky across appends while every value stays within one
  span of it (`Column.suggest_offset`, ≤1 f32 mantissa bit vs a fresh
  midpoint — a right-growing stream never exceeds that bound).
- Any precondition failure falls back to destroy + rebuild of that trace,
  which is always correct.

It then re-requests its current view through the ordinary
stale-while-revalidate path, **coalesced**: `delay: 120` with
`maxWait: 300`, so a single tick refines after the standard debounce while a
continuous stream pays at most one re-decimation/re-bin round-trip per
300 ms instead of one per tick. Parked at home, decimated traces skip the
re-request entirely when the append payload's recorded `decimation_px`
(emitted on every decimated line/area entry, §28's recorded-decision rule)
already covers the plot width — the payload itself was M4-decimated over
exactly that view. With animation configured the client routes the full
payload through `ChartView.updatePayload`, retaining one previous scene for
matching and positional interpolation while preserving append's
home/live-edge/history follow policy. Unsupported layouts snap to the new
representation without an opacity animation.
How the push travels is per-host, and the payload crosses the wire exactly
once per tick. On the anywidget comm the `spec`/`buffers` trait update (one
`hold_sync` message) is both the live push — the client applies an append
when `spec.append.seq` advances — and the notebook-reopen state; no custom
message is sent. Because a host may surface the two trait writes
non-atomically, the client listens to *both* change events, defers a torn
pair — a column that no longer fits its buffer — without consuming the seq,
and keys applied state on (seq, buffers identity), so the write that
completes the pair re-fires the apply and repairs even a same-shape tear.
The `/_xy` namespace has no synced traits, so it wraps the
same spec and buffers in a room-wide `msg` push. In both cases the client
reads the buffer layout from `spec.buffer_layout`, never from the shape of
what arrived (§5).

**`state_patch`** — `{type, state, animate, history}`, no buffers. `state` is
one view-state document (view-state.md §2: `v: 1`, optional partial `ranges`,
optional `selection`) applied by the client as a merge-patch through the same
validate → clamp → commit → emit path as a gesture, with `source: "api"`.
`animate` selects the animated transition; `history: false` opts the write
out of the client's history stack. A document the client cannot validate
(higher `v`, unknown axis or key, non-finite number) is rejected whole and
logged — never partially applied. Built by `Figure.state_patch_message`;
senders are `FigureWidget.set_view`/`select`/`clear_selection` (anywidget
comm) and `reflex_xy.set_view`/`select`/`clear_selection` (room-wide on the
`/_xy` namespace).

**`view_nav`** — `{type, op: "reset", axes?}`, no buffers. Navigation to the
home ranges, well-defined for every receiver because home ranges are
client-known; `axes` (validated against declared axes kernel-side) narrows
the reset, absent means the client's configured `reset_axes`. `"reset"` is
the only `op`: history back/forward have **no wire message** — stacks are
client-local (view-state.md §4/§5.2).

**`selection_rows`** — `{type, traces, total}` plus one u32 buffer per trace,
byte-identical in shape to the `selection` reply (same
`fig.to_shipped_indices` mask space, same `{id, count, buf, drill_seq}`
entries). Kernel-resolved from caller-supplied per-trace row indices
(`Figure.selection_rows_message`), which validates canonical indices
(bounds, integrality) and deduplicates before encoding, so `total` counts
validated unique rows. The client applies the document as a **non-durable**
*replacement* selection — every existing mask deactivates first, so traces
omitted from the message clear; never pushed to history, reported by
`state()`/`view_state()` only as the opaque `{"rows": true}` marker
(view-state.md §5.1).

All three ride the existing `msg` envelope in both transports (anywidget
comm and the `/_xy` socket.io namespace) behind the version handshake.

## 5. First-paint buffer layout: packed vs split

The first-paint payload is a data-less JSON spec plus encoded columns. The
spec's `columns` table is the addressing scheme, and it comes in two layouts:

- **Packed** (`build_payload`) — one blob. Column entries carry a global
  `byte_offset` into it. `u8` columns are followed by padding to the next
  4-byte boundary so later f32/u32 columns stay aligned. This is the layout
  used by static HTML export and the static `.xyf` payload assets; an older
  notebook output saved before appends went split may also hold a packed
  reopen blob, which the client still applies by layout declaration.
- **Split** (`build_payload_split`) — one wire buffer per column. The spec
  sets `buffer_layout: "split"`, and every column entry carries `buf` (its
  index into the buffer list) with `byte_offset: 0`. The alignment padding for
  a `u8` column is folded into that column's own buffer, and `len` still
  counts only real values, so split is a byte-identical repack of packed. This
  is what both live hosts ship at first paint — `FigureWidget`
  (`python/xy/widget.py`) and the `/_xy` namespace
  (`python/reflex_xy/namespace.py`) — and on streaming append (§4),
  with no join copy anywhere on a live path.

The browser accepts genuine `ArrayBuffer` objects across JavaScript realm
boundaries. This matters for notebook hosts such as Databricks, whose widget
manager can construct the binary comm attachment in a different realm from the
one evaluating the anywidget module: cross-realm buffers fail JavaScript's
realm-local `instanceof ArrayBuffer` test despite retaining the same binary
brand. The client verifies that brand with the intrinsic `byteLength` getter
and creates a view over the original buffer, preserving the live path's
no-re-encoding and no-extra-copy contract.

Column entries otherwise carry `len`, an optional `dtype` (`"u8"` or `"u32"`;
absent means f32), and, for offset-encoded geometry,
`offset`/`scale`/`kind`.

Decimated line/area trace entries additionally record `decimation_px`, the px
width their M4 pass was computed for (§28: every decimation decision is
recorded, never silent). The client reads it to skip a redundant at-home
re-request after a streaming append (§4).

The client picks the layout from the spec, never from the shape of what
arrived, and **a disagreement is a fatal error, not a fallback**.
`payloadBuffers` throws when the spec says `split` and the transport delivered
one buffer, and equally when a buffer list arrives without split layout.
`_columnView` throws again per column when `Number.isInteger(meta.buf)`
disagrees with `Array.isArray(buffer)`, and rejects non-safe-integer or
negative `byte_offset`/`len`, a column extending past the payload, and a
misaligned start. Aligned spans stay zero-copy; only a legacy view whose
`byteOffset` is not a multiple of 4 pays one view-sized copy.

Direct-tier scatter, bar, column and rectangle trace entries may also carry
per-mark text (interaction spec §11): `href` and `aria_label` (arrays of
string-or-null, one per shipped mark), `href_target` (`"_blank"`/`"_self"`),
and `row_text` (`{column: [string|null, …]}` for tooltip-named columns no
channel carries). They are short author strings indexed like the geometry
(NaN rows dropped), so they ride the JSON spec; no number is ever written
there. The top-level `tooltip` object may carry `footer`, a `{field}`
template. The exact `pick_result` row may carry `key`, `series` and `fields`
(§11.2) — kernel-resolved, never shipped at first paint.

Stable animation identity is the second intentional u32 use beside selection
indices. A keyed direct trace carries `keys: {lo, hi}` referring to two u32
columns that form one stable 64-bit identity per shipped mark. Aggregate and
decimated tiers omit keys and record an animation fallback rather than
materializing canonical rows in the browser.

### 5.1 Legend automatic-location metadata

An unanchored Cartesian legend whose author requested `loc="best"` has this
first-paint shape:

```json
{
  "legend": {
    "loc": "upper left",
    "auto_loc": "best"
  }
}
```

`loc` is always one concrete member of the nine-candidate set when `auto_loc`
is present. It is the Python scorer's initial decision and remains sufficient
for static writers and older clients. The optional `auto_loc` field records
semantic intent separately; `"best"` authorizes the browser to replace the
concrete location after measuring rendered geometry on resize or after a view
settles. Absence of `auto_loc` means the transmitted location is exact.

The initial Python/static location and the browser's first settled live
location choose the exact minimum score, with the canonical nine-candidate
order breaking an exact tie. After a live winner is settled, subsequent view,
resize, and LOD re-scores retain it unless a challenger lowers the normalized
occupied fraction by at least `0.05`. The exception is an empty challenger,
which always replaces an occupied current box. This live-only hysteresis keeps
near-uniform rendered occupancy from moving the legend on every settle without
blocking a clearly open candidate.

Payload builders omit the field for an explicit concrete `loc`, any legend
with `anchor`, and polar coordinates. Those are authored placements, not live
scoring requests. Receivers must likewise ignore `auto_loc` outside an
unanchored Cartesian plot.

### 5.1a Outside-top legend band

`legend.loc` may also be the canonical string `"outside top"` (every accepted
spelling is normalized to it before the wire). It never carries `auto_loc`:
the receiver reserves a band between the title and the plot, chooses the
column count from the shared glyph-advance table, and lays the legend out there
(`spec/api/styling.md`, *`loc="outside top"`*). A receiver that predates it
would token-match `top` and draw an in-plot `upper center` legend over the
marks — a silent misrender under §7's rule — so this value is what bumps the
protocol to v14.

A composition-API `loc="best"` legend also carries `"auto_outside": "top"`.
It is the payload builder's input, not a receiver instruction: it permits
`_legendfit.resolve_for_figure` to resolve `best` to `"outside top"` when every
in-plot candidate scores above zero (no empty position) and the band would hold
at least one legend row above a 40 px plot (`_band_holds_a_row`). A card too
short for that keeps its least-bad in-plot corner. In that case the
payload ships `loc: "outside top"` **without** `auto_loc`, preserving the rule
above that `auto_loc` accompanies only an in-plot concrete `loc`; otherwise it
ships the in-plot decision with `auto_loc: "best"` as before. Static export at
a different size re-resolves under the same rule. The pyplot shim never sets
`auto_outside`, so its `best` keeps Matplotlib's in-plot-only semantics.
Receivers ignore the field, which alone needs no bump (it accompanies a
concrete `loc`, like `auto_loc`); the `"outside top"` value it can produce is
the v14 change above. A static export at another size re-resolves a legend
that carries `auto_outside`, even after it resolved to the band, so a larger
export can bring it back inside an empty corner.

### 5.2 Full-payload data transition

A host receiving a replacement `{spec, buffers}` for the same mounted figure
calls `ChartView.updatePayload`. This is an in-browser operation, not a new
wire message: optional chart/trace `animation` objects and trace `keys`
metadata select the transition specified in [animation.md](animation.md).
The renderer retains at most previous+next GPU state and sends only the two
lifecycle messages above; no frame progress crosses the Python transport.

Standalone deterministic capture may include
`spec.animation_capture_progress` in `[0,1]`. It freezes the initial scene at
that progress and starts no animation clock.

## 6. Chunked base64 (standalone export only)

The comm and socket.io transports carry binary attachments natively and never
base64. Standalone HTML export has no binary channel, so `xy.export` embeds
the packed blob as chunked base64:

- The blob is sliced into `_B64_CHUNK_BYTES` = 48 MiB pieces. That size is
  divisible by 3, so every chunk but the last encodes a multiple of 3 bytes
  and its base64 carries no interior `=` padding — each chunk decodes
  independently into an exact-length region of one preallocated buffer.
- Each chunk is emitted as its own `<script>__xyChunks.push("…")</script>`
  block. A script element's source is itself a JS string, so folding all
  chunks into one block would rebuild the single-string length ceiling the
  chunking removes. Base64 text (`[A-Za-z0-9+/=]`) contains no quote,
  backslash, newline, or `<`, so it is quoted verbatim and can never close the
  element.
- `xyDecodeB64(chunks, total)` allocates `Uint8Array(total)` and prefers
  `setFromBase64`, falling back to an `atob` + `charCodeAt` loop into the
  preallocated array.

The reassembled bytes are identical to the source blob, which is what keeps
`spec.columns[i].byte_offset` valid end to end. Export warns above
`EMBED_WARN_BYTES` = 64 MiB, since base64 adds roughly a third.

## 7. Versioning and compatibility

Two independent version constants:

- **Renderer/spec protocol.** `PROTOCOL_VERSION = 15` (`python/xy/config.py`)
  rides every first-paint spec as `spec["protocol"]`; the client's
  `PROTOCOL = 15` (`js/src/00_header.ts`) is checked in the `ChartView`
  constructor. A mismatch replaces the chart element with "update the xy
  package and restart the kernel" and throws. Requests and replies carry no
  version of their own — the handshake happens once, at first paint, before
  any request is possible. The version bumps whenever a spec the old client
  would *silently misrender* becomes producible (or, as in v5, whenever the
  contract changes out from under a cached bundle). v5 changed the append
  contract (§4: split buffers, trait-ride on the widget host) — a cached
  pre-v5 bundle would otherwise wait forever for a custom append message
  that no longer exists. v6 added the symlog axis scale (`scale: "symlog"`
  + `constant` on an axis spec) and scale-coordinate density grids; a v5
  client would draw both as linear without erroring. v7 widened `colormap`
  from a built-in name to *either* a name or explicit evenly spaced RGB stops,
  and added an optional top-level `palette`; a v6 client indexes its built-in
  table with the stop array, misses, and silently paints viridis. v8 adds
  legend/colorbar geometry, named colormaps, and match-fill strokes that an
  older v7 client would accept but silently render with its old defaults. v9
  adds explicit minor tick/style tiers, the log `nonpositive` policy,
  `axis.tick_sides`/`axis.tick_label_sides`,
  scalar-normalization scale, colorbar padding and explicit-axes placement,
  exact `band_colors`/extension colors, plus `colorbar.lines` isoline overlays
  and the `line_only` body mode used by line-contour mappables; a v8 client
  would silently omit minor styling, always mask log values in the browser,
  place log ticks linearly, draw an explicit colorbar outside its supplied
  axes, substitute a fallback ramp for listed colors, silently omit contour
  levels drawn across the ramp, or incorrectly fill a line-contour colorbar
  with that ramp. v10 adds top-level `title_options`, whose entries retain
  independent left/center/right axes titles and text style. Each entry's
  axes-fraction `y` and pixel `pad` occupy a two-f32 raw geometry column
  referenced by `geometry`, keeping numeric data out of JSON. A cached v9
  client would ignore the field and silently omit non-center slots and their
  placement, so the v10 mismatch rejects it before rendering. v11 adds the
  top-level `coords: "polar"` mode plus `theta_unit`, `theta_zero`, and
  `theta_direction` on the angular axis. A cached v10 client would accept the
  same x/y columns and render a plausible Cartesian chart, so it must be
  rejected. v11 also adds the `ribbon` mark kind (the flow band behind
  `sankey`: six span columns, two resolved paints, optional semantic
  `tooltip_rows` — the ribbon geometry contract in
  `spec/api/chart-kind-contract.md`). `markOf()` falls back to scatter for
  unknown kinds, so a cached v10 client would silently draw every flow diagram
  as a point cloud of span endpoints. v12 adds resolved
  `sector`/`grid_shape` fields on the angular axis
  and `hole` plus optional `r_origin` on the radial axis, and makes
  heatmap/contour/error-bar trace schemas legal in polar coordinates. A cached
  v11 client would silently draw a full circular, centre-origin view and route
  those grid/segment traces through their Cartesian paths. The v12 handshake
  rejects that stale bundle before any of those compatible-looking wrong
  pictures can appear. v13 adds the `funnel` mark kind (per-stage symmetric
  quads: six semantic geometry columns re-labelled `pos0`/`pos1`/`lo0`/`hi0`/
  `lo1`/`hi1`, an `orientation` field, a per-stage paint channel, and semantic
  `tooltip_rows` — the funnel geometry contract in
  `spec/api/chart-kind-contract.md`). `markOf()` falls back to scatter for
  unknown kinds, so a cached v12 client would silently draw every funnel as a
  point cloud of trailing cross edges. v14 adds `legend.loc = "outside top"`
  (§5.1a), a legend band the plot shrinks to make room for. A cached v13 client
  token-matches `top` and draws an in-plot `upper center` legend over the very
  marks the band exists to keep clear, at the unshrunk plot size, so the v14
  handshake rejects it. v15 adds coordinate-based `pick` requests (`along`
  and `value`) for decimated shared-axis tooltips, and `silent` for secondary
  band picks so only the primary row invokes `on_hover`. Mixed cached client/kernel
  pairs are possible (notebook bundle caches and long-lived Reflex sessions).
  An older kernel would ignore these fields and interpret the sampled M4
  index as canonical, silently returning a wrong row. Both constants therefore
  advance to 15: the existing first-paint handshake rejects either mixed pair
  before hover requests can be sent. There is no index-only fallback for M4
  band picks. Static HTML has no kernel and retains local sample readouts.
  The optional `legend.auto_loc` field described in §5.1 deliberately did
  **not** increment v13: it accompanies an already concrete `legend.loc`, so a
  cached client that does not recognize the hint renders the same correct
  first placement and merely forgoes later adaptive re-scoring. Ignoring it
  cannot produce a structurally wrong first-paint scene. The per-mark text
  fields of §5 (`href`, `href_target`, `aria_label`, `row_text`), the
  `tooltip.footer` template and the pick-row identity (`key`, `series`,
  `fields`) did **not** increment v15 for the same reason: they are additive,
  bar value labels are ordinary text annotations every v15 client already
  draws, and a cached client that ignores the new fields renders the same
  scene, merely without links, accessible names or the extra tooltip lines.
- **Transport frame.** `FRAME_MAGIC` `"XYBF"` with `FRAME_VERSION = 1`
  versions the binary envelope separately, so the transport and the renderer
  can evolve without coupling.

Compatibility is structural rather than negotiated: the client is a committed
generated artifact (`python/xy/static/index.js`) shipped inside the same distribution as
the Python that produces payloads, and `reflex_xy` deliberately does not
package its own copy — `assets.register()` symlinks the client out of the
installed `xy` distribution, repairing a stale link if the install moved. The
JS that renders a payload is therefore always the build that shipped with the
Python that produced it. The protocol check exists for the case that survives
this: a browser holding a cached bundle against a restarted kernel.
