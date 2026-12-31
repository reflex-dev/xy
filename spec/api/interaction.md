# Interaction and events

This document is the authority on which browser interactions exist, which are
configurable, and what every event payload contains. Selection, hover, click,
and crosshair shipped in PRs #103/#105. The per-axis pan/zoom, reset, and
view-event contract is specified in full by
[`../design/pan-and-zoom-configuration.md`](../design/pan-and-zoom-configuration.md)
and summarized here; where the two agree this document governs the surface and
that one governs the rationale. Where another spec describes an interaction as
"free" or "always on" (e.g. [chart-kind-contract.md](chart-kind-contract.md)
§"What you get for free"), this document governs.

Implementation: `python/xy/components.py` (`interaction_config`, `Chart`,
`FacetChart`), `python/xy/_figure.py` (`set_interaction`,
`_interaction_spec`), `python/xy/channel.py` (kernel-side dispatch),
`js/src/53_interaction.ts` (gestures, modebar, view state machine),
`js/src/50_chartview.ts` (flag resolution, link channel),
`python/reflex_xy/` (Reflex event props).

## 1. How a switch resolves

`Figure.interaction` starts empty. `_interaction_spec` serializes only keys
that were explicitly set, so an unset switch is *absent* from the wire spec,
not `False`. The client resolves each read through
`_interactionFlag(name, fallback = false)`: an absent key takes the call
site's fallback; a present key is enabled only when it is exactly `true`.
The fallback therefore *is* the default, and it differs per switch.

The viewport keys that are not plain booleans — `default_drag_action` (a
string), `pan_axes`/`zoom_axes`/`reset_axes` (axis-ID tuples), and
`zoom_limits` (an axis-keyed magnification map) — serialize verbatim when set
and are absent otherwise; the client fills their defaults (all declared axes,
`"auto"`, `(1.0, None)`). Python validates them at chart construction, so a
malformed policy fails before it reaches the wire (§2.1).

`Chart` writes the interaction dict in three passes: chart-level keyword
arguments, then any `xy.interaction_config(...)` children in order, then a
final pass derived from the attached handlers (`components.py:2736-2740`).
That last pass is not a defaulting step — it overwrites. Passing `on_hover=`
together with `hover=False` yields `hover=True`.

## 2. `xy.interaction_config(...)`

`python/xy/components.py:2437`. The boolean switches below are `Optional[bool]`
and default to `None` (leave unset). "Default" is the client-side behavior when
the switch is never set. The non-boolean viewport keys — `default_drag_action`,
`pan_axes`, `zoom_axes`, `zoom_limits`, and `reset_axes` — are in §2.1.

| Switch | Default | Effect when disabled |
| --- | --- | --- |
| `hover` | off | Suppresses the `xy:hover` and `xy:leave` DOM events. The tooltip still renders and the kernel `pick` round-trip still runs; only the event surface is gated. |
| `click` | off | `_click` returns immediately: no `xy:click` event and no `click` message to the kernel. |
| `select` | on | Suppresses the `xy:select` event and the `select_clear` message, removes the modebar Selection menu, and (with `brush`) disables shift-drag. |
| `brush` | on | Same conjunction: `canBrush = brush && select` (`53_interaction.ts:115`) gates every selection drag and the modebar Selection menu. |
| `crosshair` | off | The two guide elements are created only when the flag is true, at init (`53_interaction.ts:80`). Not togglable after mount. |
| `navigation` | on | Master gate on pointer-drag pan, wheel zoom, box-zoom drags, dblclick reset, and every modebar viewport control. Selection-mode double-click clear is a selection action and is unaffected. |
| `pan` | on | Plain-drag pan is ignored, the modebar Pan button is not built, and every zoom-enabled axis is contained (§2.2). Requires `navigation`. Pans `pan_axes` (§2.1). |
| `zoom` | on | Master zoom gate: wheel zoom, box zoom, and the zoom actions inside the modebar menu are all ignored. The same dropdown can remain for view history when `history` is on. Requires `navigation`. Zooms `zoom_axes` (§2.1). |
| `wheel_zoom` | on | Cursor-anchored wheel/trackpad zoom is ignored and the page keeps scrolling; box and button zoom are unaffected. Requires `navigation` and `zoom` (`53_interaction.ts:271-273`). |
| `box_zoom` | on | Box-zoom drags and the modebar Box Zoom button are removed, and `default_drag_action="zoom"` has no usable drag tool. Requires `navigation` and `zoom` (`53_interaction.ts:112-113`, `50_chartview.ts:419`). |
| `zoom_buttons` | on | The modebar Zoom In (×0.5) / Zoom Out (×2) commands are removed; wheel and box zoom keep working. Requires `navigation` and `zoom` (`53_interaction.ts:883`). |
| `double_click_reset` | on | Double-click (in `pan` or `zoom` mode) no longer resets the view. The modebar Reset View button and selection-mode double-click clear are unaffected. Requires `navigation` only — reset is independent of `zoom` (`53_interaction.ts`). |
| `history` | on | Removes Back/Next from the modebar zoom menu and stops durable-state snapshotting entirely (`57_viewstate.ts`). The full history contract is [`../design/view-state.md`](../design/view-state.md) §4: a client-local 64-entry stack of durable-state snapshots, coalesced per gesture by `interaction_id`; linked and history-sourced writes never push; reset pushes (Back undoes a double-click). |
| `link_group` | unset | See §4. |
| `link_axes` | all declared axes | See §4. |

`link_select` is the one linking switch `interaction_config` does not expose:
the table above carries `link_group` and `link_axes`, and
`Figure.set_interaction` adds `link_select` (`_figure.py:257`). It is
reachable there and via `facet_chart(link_select=True)` (§6). Its default is
off.

Selection additionally requires a point-pickable trace: `canBrush` and the
modebar Selection menu both test `this._pickable`, which is true only when
some GPU trace has `pointPick` and is not an undrilled density tier.
Selection visuals are continuous across drill swaps (§34): the client
retains the last brush geometry in data space (`_lastBrush` — set on every
box/lasso send, adopted from enriched kernel replies that echo
`bounds`/`polygon`, cleared on `select_clear` and empty selections). When a
re-drill ships a new subset, `lodRestoreBrushMask` re-derives the mask
locally from the decoded window coordinates — the same containment test the
kernel runs for range predicates — so the highlight never blinks out while
the kernel's authoritative reply round-trips. Stale kernel masks (mismatched
`drill_seq`) are still dropped, as before.

Pickability is *dynamic* for density traces — drill-in to exact points grants
it, drill-out revokes it — so the Selection trigger is built whenever the
`brush`/`select` flags allow it and its visibility tracks `_pickable` live:
every recompute funnels through `ChartView._updatePickable()` (initial build,
kernel payload swaps — including in-place `updatePayload` transitions — drill
updates, and drill drop), which also calls
`_syncModebarSelect`. Losing pickability hides the trigger, closes its menu,
and reverts an active `select*` drag mode to `pan`; regaining it (including a
re-drill) shows the trigger again. Regression coverage:
`tests/test_modebar_select_drill.py`; the headless render smoke
(`scripts/render_smoke_nonumpy.py`) pins both sides of the mask contract —
`sstale`/`sfresh` gate kernel masks on `drill_seq`, and `srestore` asserts the
retained brush re-derives a provisional mask across a drill swap.

### 2.1 Axis policy, drag mode, and zoom limits

These keys are not booleans. They scope the actions above to concrete axes and
bound how far zoom may travel. Python validates them at chart construction, so
an empty tuple, an unknown or undeclared axis ID, or a zoom-limit interval that
omits home magnification `1.0` fails before serialization. The full contract,
including per-source semantics and the shared clamp pipeline, is
[`../design/pan-and-zoom-configuration.md`](../design/pan-and-zoom-configuration.md).

| Key | Type | Default | Role |
| --- | --- | --- | --- |
| `default_drag_action` | `"auto" \| "none" \| "pan" \| "zoom" \| "select" \| "select-x" \| "select-y" \| "select-lasso"` | `"auto"` | Initial tool for an unmodified primary-button drag. `"auto"` resolves pan → box zoom → rectangular select → none. `"zoom"` means **box zoom for drag only**; it does not touch wheel, button zoom, or double-click reset. `"none"` additionally releases the wheel to the page (embedded charts must not trap page scroll) and disables double-click reset. The modebar can change the live tool without mutating this configured default. |
| `pan_axes` | axis-ID tuple | all declared axes | Concrete axis IDs a pan gesture may translate freely. An axis excluded here while zoom can navigate it is **contained** (§2.2). |
| `zoom_axes` | axis-ID tuple | all declared axes | Concrete axis IDs wheel, box, and button zoom may scale. Selecting `"y"` never implies `"y2"`. |
| `reset_axes` | axis-ID tuple | enabled `pan_axes` ∪ enabled `zoom_axes` | Axis IDs restored by reset. Resolved client-side; the modebar Reset button hides when it resolves empty. |
| `zoom_limits` | `(min, max)` pair, or axis-ID → pair map | `(1.0, None)` per zoom axis | Magnification bounds relative to each axis's home span (`magnification = home_span / current_span`). The default stops zoom-out at the home window. Each interval must contain `1.0`; `(None, None)` opts an axis out. A bare pair broadcasts to every `zoom_axes` entry; a map applies per axis and missing selected axes inherit `(1.0, None)`. Python normalizes both forms to an axis-keyed wire map. |

Axis policies are filters, not permissions: they never grant an action whose
capability switch is off, and a disabled capability may still carry a dormant
policy for reuse. Bounds set by `x_axis(bounds=…)` clamp position and maximum
span after `zoom_limits`, on every mutation path.

### 2.2 Containment of pan-locked axes

Cursor-anchored zoom is a scaling composed with a translation
(`Δcenter = span · (anchor − ½) · (1 − f)`), so merely excluding an axis from
the pan *gesture* would leave its position reachable through zoom: a zoom-in /
zoom-out chain at two cursor positions is an exact pan. Exclusion from pan
therefore means containment, not gesture removal.

Polar radial zoom is the deliberate exception to cursor anchoring: it always
uses anchor `0`, preserving `r_min` and scaling only `r_max`. An interior radial
anchor would lift the minimum and turn an ordinary disc zoom into an annulus.
It is also the exception to `zoom` defaulting on: because the centre is a fixed
point, zooming a constant-rim composition (pie, radial bar, gauge, radar) crops
it instead of navigating it, so `coords="polar"` resolves `zoom` to `False` and
ships the flag explicitly. `wind_rose` — whose radius is a frequency count —
ships `True`, and `interaction_config(zoom=…)` overrides either. Theta pan/zoom,
box gestures, selection, brush, and crosshair are disabled for polar; see
`spec/design/polar-axes.md` §8.

An axis is **contained** when zoom navigation can change it but pan cannot:
`navigation` and `zoom` are enabled, the axis is in `zoom_axes`, and either
`pan` is off or the axis is outside `pan_axes`. A contained axis's window can
never extend past its home extents, on any mutation path — pan, wheel, box,
and button zoom, linked ranges, and programmatic updates share one clamp.
Inside that envelope the axis stays live: zoomed in, plain drag still slides
its window (containment bounds the motion instead of dropping the axis from
the gesture) and pins flush at the home extent; at home magnification it
cannot move at all. Consequently `zoom_limits` values that would allow
magnification below `1.0` cannot carry a contained axis past its home window.
Containment tightens the positional envelope only; an explicit
`x_axis(bounds=…)` narrower than home still wins, and axes outside
`zoom_axes` need no containment because nothing can change their span.

## 3. Event surface

Every event is a `CustomEvent` on the chart root (`bubbles`, `composed`),
named `xy:<name>`. `view` is `_eventView(source)` —
`{ranges: {axisId: [lo, hi]}, x0, x1, y0, y1, source}` in data coordinates. The
per-axis `ranges` map is canonical and covers every declared axis (including
independent secondary axes such as `y2`); `x0`/`x1`/`y0`/`y1` are compatibility
aliases for `ranges.x`/`ranges.y` (`50_chartview.ts`, `_eventView`).

| Event | Detail |
| --- | --- |
| `xy:hover` | `{row, trace, index, view}` plus the structured payload `{active: true, cursor: {px, data}, points}` (view-state.md §7.1) — genuinely additive; the kernel's exact-value reply re-dispatches with `exact: true` and a refreshed payload. `cursor.px` is chart-root-relative pixels; `cursor.data` is keyed by **exact axis ID** with one entry per declared axis; each `points[]` entry carries `trace` (series name), `index`, `row`, its `x_axis`/`y_axis` bindings, and the series `color`. Under `xy.tooltip(mode="x"\|"y")` (§7.3) `points[]` holds one entry per series in the band and `row`/`trace`/`index` describe the first. |
| `xy:leave` | `{view, active: false}` with `source: "leave"`. Dispatched by canvas pointer exit and by a document-level missed-leave backstop: browsers skip boundary events when the element under a stationary cursor changes (page scroll, hit-test churn), so while a pointer-owned readout is live, a `pointerover` whose target left the chart root runs the same exit path (`53_interaction.ts` `_pointerHoverExit`). Keyboard readouts are exempt — they survive mouse movement elsewhere and are dismissed by `Escape`. |
| `xy:click` | `{x, y, view, row, trace, index}`; `row`/`trace`/`index` are `null` when the click hit no mark. Keyboard activation (Enter/Space on a focused mark, §11) dispatches the same event with `screen` and `modifiers`. A mark `href` (§11) is followed after the event, whether or not `click` is on. |
| `xy:brush` | `{range: {x0, x1, y0, y1}, view}` for box/axis-range drags, or `{polygon: [[x, y], …], view}` for lasso. |
| `xy:select` | `{total, view}` — the resolved count after the kernel replies, or `total: 0` on clear. |
| `xy:view_change` | `{ranges, source, axes, phase, interaction_id}` plus `x0`/`x1`/`y0`/`y1` aliases, coalesced to one dispatch per animation frame. Fields explained below. |
| `xy:legendtoggle` | `{name, hidden, traces, category?}` — a legend row hid or showed what it stands for (§10). One per changed row, including every row a double-click isolate changes. |
| `xy:legendisolate` | `{name, isolated, traces, category?}` — a legend double-click isolated one entry (`isolated: true`) or restored every entry (`false`); dispatched after that gesture's per-row `xy:legendtoggle` events (§10). |

A view event carries four fields beyond `ranges`/aliases. `source` names the
input that caused the change — exactly one of `pan_drag`, `wheel_zoom`,
`box_zoom`, `zoom_in`, `zoom_out`, `reset`, `linked`, `programmatic`, `api`
(a `state_patch` write, view-state.md §5), or `history` (Back/Forward). A
handler that must not react to its own writes filters on `source` — the
loop-safety discipline for `on_view_change` → `set_view` bridges. `axes`
lists only the axis IDs that actually changed after clamping, so a one-axis
zoom on a dual-axis chart reports one ID. `phase` is `update` during a
continuous gesture and `end` on its final frame (`start` is reserved but not
currently emitted); discrete commands — zoom in/out, reset, box zoom,
programmatic — emit `end` only. `interaction_id` is a monotonic id shared by
every event of one continuous gesture. The kernel coerces `source` and `phase`
with `str(...)`, defaulting to `"view"`/`"end"` when absent
(`channel.py:246-253`).

Local DOM `xy:view_change` events are always dispatched. On the wire,
`phase: "end"` events always ship (one rAF-coalesced message per gesture —
they feed the kernel's `view_state()` cache, view-state.md §5.1); `"update"`
phases are gated on *listener presence*, not a switch: the anywidget path
streams them only when Python sets the derived `_transport_view_change` flag
— which it does iff an `on_view_change` callback exists (`widget.py`). The
kernel folds every well-formed view event into the figure's durable-state
cache and then invokes the callback when one is registered (`channel.py`).
There is no public `view_change`
configuration flag; linked-figure broadcast is separate again (§4).

Three further events report GL context lifecycle rather than user intent.
They carry no `view`, and no interaction switch gates them:

| Event | Detail |
| --- | --- |
| `xy:context_lost` | `{loss_count}` — the canvas lost its WebGL2 context (`50_chartview.ts:693`). |
| `xy:context_restored` | `{loss_count, restore_count}` — a live frame is back (`:775`). |
| `xy:context_restore_failed` | `{loss_count, message}` — recovery gave up; the root is replaced with an error string (`:761`). |

Those eleven are the whole `xy:` surface — every one goes through
`_dispatchChartEvent` (`50_chartview.ts`), and there is no other
`CustomEvent` dispatch in `js/src/`.

Kernel-side callbacks (`python/xy/channel.py`), wired through
`Chart(on_hover=…, on_click=…, on_brush=…, on_select=…, on_view_change=…)`:

- `on_hover(row)` / `on_click(row)` — the picked row dict resolved by
  `fig.pick(trace, index, drill_seq)`. Not called when the pick misses.
  The row carries the mark's identity when the mark declares one (§11):
  `series` (the trace name), `key` (the row's `key=` value) and `fields`
  (the `event_fields=` columns).
  A shared-axis band (§7.3) picks every row it lists but marks all except
  its primary row `silent`, so `on_hover` fires once per band, with the row
  `xy:hover` names as primary.
- `on_view_change(view)` — `{"ranges", "source", "axes", "phase",
  "interaction_id"}`, plus `"x0"/"x1"/"y0"/"y1"` aliases when `x`/`y` are
  present. A legacy `{x0, x1, y0, y1}` message with no `ranges` is still
  accepted and normalized into a `ranges` map (`channel.py:217-258`). The
  handler is a no-op unless a callback is registered.
- `on_brush(brush)` — `{"x0", "x1", "y0", "y1"}` for a range select, or
  `{"polygon": [[x, y], …]}` for a lasso.
- `on_select(Selection)` — canonical row indices per trace, not JSON.
  `on_brush` always fires before `on_select` for the same gesture; that
  ordering is an invariant and is tested.

Reflex props (`python/reflex_xy/component.py`) are the live-mode
mirror: `on_point_hover(row)`, `on_point_click(row)`,
`on_select_end({total, x0, x1, y0, y1, polygon, cleared})`, and
`on_view_change(msg)`. Point envelopes lift the §11 identity to top-level
`key`, `series` (each `None` when unset) and `fields` (`{}` when unset),
mirrored field for field by `python/reflex_xy/events.py`.
`on_view_change` is resolved in the browser and never
reaches the kernel — `XYChart.jsx` intercepts the outgoing `view_change`
message and invokes the handler directly, because the socket namespace
registers no Python-side view callback. `on_hover(payload)` receives the
full structured §7.1 payload (view-state.md), resolved entirely in the
browser, so it works on static charts too; passing it flips the client's
`hover` interaction flag for that mount. `on_point_hover` remains the
narrow legacy row form — its argument shape is unchanged by design.

Programmatic control is the write-side mirror of these events: kernel-connected
charts expose `set_view` / `reset_view` / `select` / `clear_selection` /
`view_state` (Chart and `FigureWidget`), and `reflex_xy` exposes the same
verbs out-of-band by token, room-wide. The full contract — the durable state
document, clamping identical to gestures, `source: "api"` tagging, and why
rows-selections are non-durable — is
[`../design/view-state.md`](../design/view-state.md) §5; the wire messages
are in [`../design/wire-protocol.md`](../design/wire-protocol.md) §4.

## 4. Linking

`link_group` names a `BroadcastChannel` opened as `` `xy:${group}` ``
(`50_chartview.ts:487`). Every view instance mints a random `_linkedSource`
id and drops messages carrying its own id, so a figure never re-applies its
own broadcast. Because the transport is `BroadcastChannel`, linking spans
tabs and windows of the same origin, and is a no-op where the constructor is
unavailable.

View messages carry the emitting figure's `_eventView` detail (the full
`ranges` map). A receiver copies only the axis IDs in its own `link_axes` —
resolved against *declared* axes, so a secondary `y2` links when both peers
declare it and any absent or non-matching ID is left alone — onto its current
view, rejects non-finite results, clamps to its own bounds, and applies the
result with `animate: false`, `source: "linked"`, and `broadcast: false` so the
update does not echo (`50_chartview.ts:591-609`). Outgoing axes are the mirror:
`actually-changed ∩ link_axes`. Applying a linked view does **not** consult
local `navigation`/`pan`/`zoom`, so a read-only chart (`navigation=False`) still
follows its link group — the mechanism behind an overview-plus-linked-detail
pairing.

Broadcast has no dedicated switch. `_emitViewChange` runs on every committed
view change: it always dispatches the local DOM event, sends kernel/Reflex
transport only when a listener is registered (§3), and calls
`_broadcastLinkedView` when a link channel exists. Linked figures therefore
stay in sync whether or not anything listens for view events.

Selection messages are gated on `link_select` at both ends. The payload is
one of `{clear: true}`, `{range: {x0, x1, y0, y1}}`, or `{polygon: [...]}`;
the receiver applies it locally with `dispatch: false`, so a linked selection
updates the peer's rendering without re-emitting its own events.

## 5. Gesture map

From `js/src/53_interaction.ts`. `shift` is the only modifier key the
renderer reads anywhere in `js/src/`.

| Gesture | Action | Requires |
| --- | --- | --- |
| Plain drag | The resolved drag mode — pan by default (`default_drag_action`, §2.1) | mode-dependent; pan needs `navigation` and `pan` |
| **Shift**-drag | Box select, overriding the current drag mode (`53_interaction.ts:117`) | `brush`, `select`, `_pickable` |
| Drag in `select` / `select-lasso` / `select-x` / `select-y` mode | That selection shape | `brush`, `select`, `_pickable` |
| Drag in `zoom` mode | Box zoom, fitting `zoom_axes` on release | `navigation`, `zoom`, and `box_zoom` |
| Wheel | Cursor-anchored zoom of `zoom_axes`, factor `1.0015 ** deltaY`; `preventDefault`. Polar instead scales only `r_max` about fixed `r_min`. The active drag tool never disables it — box-zoom and select tools are drag-only — except `none`, which releases the wheel to the page | `navigation`, `zoom`, and `wheel_zoom` |
| Double click in `pan` or `zoom` mode | Reset `reset_axes` to home (animated); does **not** clear selection | `navigation` and `double_click_reset` |
| Double click in `select` / `select-lasso` / `select-x` / `select-y` mode | Clear the active selection and, for lasso, its editable polygon; no-op when no selection exists | active selection |
| Click without drag | Pick; a drag past threshold sets `_ignoreNextClick` and swallows the click. A hit mark with an `href` (§11) then opens it | `click`, or a mark `href` |
| Pointer down on a lasso vertex handle | Drag that vertex; re-runs the selection on release | an existing lasso |
| Double click a lasso vertex handle | Remove that vertex and re-run the selection; no-op at the three-vertex polygon minimum | an existing lasso with at least four vertices |
| Hover an axis band (tick strip + 6 px plot-side gutter) | Resize cursor (`ew-resize` x, `ns-resize` y) when the axis can zoom; a pan-only axis shows a grab hand (`grabbing` while dragging) | axis navigable: `navigation` and (`pan` ∧ in `pan_axes`, or `zoom` ∧ in `zoom_axes`) |
| Wheel over an axis band | Cursor-anchored zoom of **that axis only** | `navigation`, `zoom`, `wheel_zoom`, axis in `zoom_axes` |
| Drag **along** an axis band | Pan that axis only (containment clamps as in §2.2) | `navigation`, and `pan` ∧ in `pan_axes` (or contained) |
| Drag **across** an axis band | Marks a span along the axis, box-zooms to it on release (the one-axis `select-x`/`select-y` shape) | `navigation`, `zoom`, `box_zoom`, axis in `zoom_axes` |
| `ArrowRight`/`ArrowDown`, `ArrowLeft`/`ArrowUp`, `Home`, `End` | Keyboard traversal of pickable points, funnel stages and compact bars in data order (§11) | pickable points or bars |
| `Enter` / `Space` on the focused mark | `xy:click` and the kernel `click` message, then the mark's `href` (§11) | `click`, or a mark `href` |
| `Escape` | Dismiss the readout and invalidate the in-flight pick | — |

A box gesture counts as moved past 3 px in either axis; a lasso needs at
least 3 sampled vertices, sampled at 3 px spacing and capped at 2048. In
`select-x` the y bounds are replaced with the full current view and in
`select-y` the x bounds are, so those modes brush one axis.
An existing lasso remains rendered until a replacement selection gesture
crosses that movement threshold; a plain click or sub-threshold pointer jitter
does not temporarily hide or replace it.

Pointer capture is scoped to one browsing context, so a gesture whose button is
released outside an embedding iframe may never deliver `pointerup` to the
chart. Every capture-owning gesture still terminates deterministically: a pan
finalizes at its last in-frame view and emits its one `end` event, and a
gesture that needs a release coordinate it never received rolls back to its
last committed state — selection and box-zoom restore the previous selection,
a lasso-handle edit restores the prior vertex, and modebar dragging ends at its
last in-frame position. Re-entering the chart never resumes the gesture. The
detection mechanism and its scope are in
[`../design/pan-and-zoom-configuration.md`](../design/pan-and-zoom-configuration.md).

Axis bands are geometric scopes, not new state: secondary axes get their band
on their own side (`y` left, `y2` right, top-side x axes on top), so scoping
needs no modifier keys, and a band gesture is an ordinary interaction with a
one-axis `axes` list — history and events see nothing new.

**Zoom limits.** Every factor zoom — wheel, modebar Zoom In/Out — goes
through `_zoomAxisRange` (`53_interaction.ts:1661`) and stops at two
boundaries:

- *Zooming in* stops at the dossier §16 precision floor: if either axis's
  next span would fall below ~1 part in 10¹² of the anchor's magnitude, the
  whole step is ignored — neither axis moves.
- *Zooming out* stops at the home view, per axis: when a factor-out step
  would grow an axis's span to or past its home (`view0`) span, that axis
  snaps exactly to home. The two axes clamp independently, so a view that
  was box-zoomed anisotropically (X and Y narrowed by very different
  factors) recovers the home aspect on zoom-out instead of the less-zoomed
  axis overshooting far past home and flattening the point cloud. Factor
  zoom-out therefore never takes the view beyond home; regions outside the
  home view are reached by panning or box-zooming, subject to axis bounds.

Box zoom is bounded separately: a drag whose data rectangle would collapse a
span below f32 resolution is ignored as degenerate.

The modebar exposes the same actions: Pan; a zoom menu containing Back/Next
view history (when `history` is on — enabled only when the corresponding stack
side is non-empty), Zoom In (×0.5),
Zoom Out (×2), Box Zoom, and Reset View; and a selection menu with Box
Select, Lasso Select, X Range, and Y Range. Each menu is built only when its
flags allow it, and the whole bar is hidden when it does not fit inside the
plot box — hiding is a fit state, not a capability change, and wheel/drag
gestures keep working without it.

## 6. Facet-level linking

`facet_chart(..., link=…, link_select=…)` (`python/xy/components.py:4480`; normalization in `FacetChart.__init__`,
`components.py:3514`).
`link` accepts `True` (normalized to `"both"`), `False`/`None`, `"x"`, `"y"`,
or `"both"`; anything else raises. `link_select` is a strict bool.

`link` expands to `linked_dims`, and each linked dimension is forced into the
shared-domain set alongside `share_x`/`share_y` — a linked axis must start
from the same domain or the first interaction would make panels jump between
incomparable views. When `linked_dims` is non-empty *or* `link_select` is
set, every panel figure receives a common `link_group`: an existing panel
group id if one is present, otherwise `xy-facet-<8 hex>`. `link_axes` is set
to exactly `linked_dims`, so `link_select=True` with `link=None` produces an
empty `link_axes` — panels share selections and nothing else. `link_select`
is written straight into each panel's interaction dict.

## 7. Tooltip anchoring

The hover tooltip is anchored in data space, not at the cursor
(matplotlib's data-coordinate-annotation contract;
`js/src/52_tooltip.ts`, `_setTooltipAnchor` / `_repositionTooltip`):

- At pick time the hovered point's data coordinates are recorded against the
  trace's own axis pair. Category rows carry labels rather than numbers, so
  their numeric anchor is derived from the pick position instead. The
  kernel's exact-pick reply sharpens the f32-decoded anchor to full f64
  (dossier §16).
- Every draw reprojects the anchor, so the tooltip rides its point through
  pans, zooms, and reset animations — including view changes that happen
  without a pointermove: modebar Reset View, dblclick home, wheel zoom, and
  views applied from link-group peers. It never floats at a stale screen
  position describing a point that is no longer there.
- When the anchor's projection leaves the plot rect the tooltip hides,
  rather than clamping to an edge that would misrepresent where the point
  is. The retained anchor may bring it back if a later view change returns
  the point to view — but every explicit hide path clears the anchor, so a
  dismissed tooltip cannot resurrect on a subsequent draw.
- Placement: 12 px gap beside the anchor, flipped above when below does not
  fit, clamped to the canvas with a 4 px edge margin.
- Keyboard traversal can focus a point outside the current view; its readout
  keeps the edge-clamped placement (the anchor is dropped when its
  projection starts outside the plot rect).

### 7.3 Shared-axis bands (`xy.tooltip(mode="x")`)

`mode="nearest"` is the behaviour above: the pointer must land within 12 px
of a mark. Unset, `line_chart` and `area_chart` resolve to `mode="x"` (as
Plotly's line charts use `"x unified"`) unless the tooltip has a custom
`render`, which describes one hovered row, or the chart is polar, which has no
band axis; every other chart resolves to `"nearest"`. An explicit mode always
wins. The resolution happens at build (`_default_tooltip_mode`,
`components.py`), so a line chart with no tooltip child still ships
`tooltip: {"mode": "x"}`.

The kind is the factory's, never inferred from the marks: `xy.chart(...)` is
the neutral kind and stays on `"nearest"` whatever it holds, keeping its
default payload identical to the engine figure's. The Reflex composed form is
the one place a kind is inferred, because it has no other way to name one:
`reflex_xy.chart(*nodes, data=…)` is the only data-bound form that takes
several marks and always compiles as `"chart"`. Holding only `line` and `area`
marks, it is built as a `line_chart` and takes this default
(`reflex_xy/plan.py::_chart`; reflex-integration.md, **Factories**).

`mode="x"` (and `mode="y"`) trades the nearest-point hit target for Recharts'
axis tooltip and Plotly's `hovermode="x unified"`: only the pointer's
coordinate along the band axis picks the data, the perpendicular coordinate
is ignored entirely, and the whole plot height (width) is the hit target.
Wire: `tooltip.mode`, shipped only when not `"nearest"`.

- Every eligible series snaps to its point nearest the pointer along the
  band axis (`_nearestCpuIndexAlong`, `50_chartview.ts`); the closest of
  those to the pointer sets the band, and every series whose snapped point
  projects to the same coordinate (within 0.5 CSS px — f32 decode noise, not
  a different x) joins it (`_bandHits`). Index-aligned series therefore read
  as one band whose boundaries fall halfway between adjacent points; a
  series with no point at that coordinate is omitted rather than guessed.
- **Decimated lines/areas:** M4 keeps different x samples for each series;
  sampled-coordinate equality must not drop a series whose canonical grid
  contains the band coordinate (FarhanAliRaza's 1M-point random-walk repro).
  With a kernel, every decimated candidate joins and requests its nearest
  canonical point at the band's coordinate, through its own bound axis. The
  pick carries `along` and `value`, never interprets the sampled vertex index
  as a canonical row, and replaces the readout and active dot with the exact
  row. Sorted x uses neighbouring canonical rows, with invalid gaps searched
  in vectorized blocks of at most 4096 rows; y scans canonical values;
  ties choose the earlier row and distances use the axis scale. The cursor
  remains at the selected band coordinate. Standalone HTML has only M4
  samples, so it retains sampled-coordinate joining and local readouts. This
  tier decision is also recorded in dossier §28. Regression:
  `test_browser_decimated_band_resolves_canonical_rows` (1M-point ramps and
  random walks, real kernel replies, 60-position sweeps).
- Eligible series are point, line and area marks with retained CPU columns,
  and bars. During width transitions, band extents, perpendicular visibility
  and ordinary bar hover use the shader's interpolated width, not the settled
  width; interpolation is active only with the same three transition buffers
  as the bar shader. Cursor spans are recomputed on every draw, including
  the final transition frame, without requiring pointer movement. Resource
  teardown clears the band before releasing its retained CPU columns. A bar's footprint along its position axis
  (`pos ± width/2`, in plot pixels) is its band extent: the pointer anywhere over the bar selects
  it, and bars whose footprints touch chain into one band — so the slots of
  a grouped category read as one band listing every series, a stacked
  category as one band of cumulative tops (the same rows nearest mode
  shows), and two bar calls with a gap between them as two bands. The
  cursor and the title then sit on the chain's centre — the category — not
  on the anchor slot, and the title takes the category label lookup. Bars
  get no active dot: the bar is the mark. Density tiers, rectangles,
  ribbons, funnels, heatmaps and segments keep their own hover geometry and
  never join a band. An ordinary hit on one of these marks takes precedence
  in a mixed chart; elsewhere the eligible series still form a band. The
  preliminary CPU hit test inspects only the excluded geometry, without
  scanning ordinary series' retained points.
  Legend-hidden series are out (§10). Polar charts have
  no band axis and fall back to nearest.
- The tooltip shows the band coordinate as its title (or the authored
  `title` template resolved against the anchor series' row), then one row per
  series in band order: the series name painted in the series colour, then
  its value along the other axis — or the authored `fields`, minus the band
  field — through the same `format` grammar. A `fields` list naming only the
  band field therefore leaves the rows as names alone: the title already
  carries that value, and falling back to the default would ignore the
  selection. An empty `fields` list still means unset, as in nearest mode. It **follows the pointer**: the
  one exception to the data-space anchoring above, because a band has several
  points and the cursor already marks it. The `tooltip_cursor` DOM slot draws
  that line across the plot at the snapped coordinate, reprojected on every
  draw exactly as an anchor would be. It hides when the coordinate leaves the
  plot — except where the band is a bar, which joins while any part of its
  footprint overlaps: a bar clipped by the plot edge can be selected with its
  category centre outside, and the cursor is then drawn on the part of the
  footprint that is visible rather than dropped, so the tooltip is never left
  with nothing locating it.
- Every series in the band gets an active dot, drawn from its CPU columns
  rather than its vertex buffer (a smoothed or stepped line's vertex index is
  not its data index) in the series colour. Adding it exposed that the
  nearest-mode highlight dot had stopped rendering at all: the full point
  program multiplies fill alpha by the per-item `a_style.x` factor, the
  regular scatter draw moved to the simpler point program that never sets
  that constant attribute, and `_drawHoverPoint` inherited its default of 0.
  It now sets every constant attribute and stroke uniform the program reads
  (`tests/test_tooltip_band.py::test_browser_nearest_hover_highlight_is_visible`).
- `xy:hover` fires once per band change with `points[]` carrying one entry
  per series in band order; `row`/`trace`/`index` describe the first. One
  `pick` goes to the kernel per series; each exact reply replaces its own row
  and re-renders, and the last one re-dispatches `xy:hover` with
  `exact: true`. A reply is matched to its row by `seq` and series, never by
  row index: the pick carries the shipped index and the reply the canonical
  one, which differ once NaN rows were dropped (§19). Comparing them
  discarded every reply on such a series, so its band never turned exact
  (`tests/test_tooltip_band.py::test_browser_band_reply_names_the_canonical_row`).
  The exact row keeps the shipped index it was requested at for lookups into
  its own series' client arrays (a tooltip field that series supplies, the
  default time precision). A field another series supplies is still read at
  that series' nearest sample. The row's `index` stays canonical for events
  (`test_browser_band_exact_row_keeps_its_time_precision`).
  Every pick but the first carries `silent: true`, so the
  kernel's `on_hover` runs once per band, for that first row. The Reflex
  wrapper raises `on_point_hover` from the `exact: true` re-dispatch in every
  mode, with a point envelope (reflex-integration.md, hover events) built
  from its `row`: the single hovered row in nearest mode, and here one row
  per band, the primary one. It
  used to raise it from every `pick_result` frame, which under a band left
  the handler with whichever series answered last
  (`tests/reflex_socket_connection.cjs`). Its throttle
  (reflex-integration.md, hover events) is not per band: it fires at most
  once per 120 ms, the latest band replacing any pending row, so a band the
  pointer crosses inside that window is skipped.
- `xy.tooltip(show=False, mode="x")` keeps the hover contract — `xy:hover`
  with `points[]`, the kernel picks, the active dots — and drops only the
  tooltip element and the cursor line, as nearest mode drops only the
  element.
- The active dots draw through a scratch VAO owned by the view's current GL
  context. `_initGl` forgets it before rebuilding (a handle from a lost
  context binds with `INVALID_OPERATION`, and the recovery frame's error
  check would then reject every restore while a band was up — §18) and
  `destroy()` deletes it, so a band tooltip neither strands a context
  restore nor leaks into the shared host
  (`tests/test_tooltip_band.py::test_browser_band_survives_context_loss_and_destroy`).
- Keyboard traversal is unchanged: it walks single points, and starting it
  clears the band. Static exports are unaffected (tooltips are live-only).

Live capture: `spec/assets/tooltip-x-band.png` — the pointer (red ring) far
above Page B, the band tooltip, the cursor line, and both active dots.

### 7.4 Value formatting (`xy.tooltip(format=...)`)

One grammar resolves the tooltip values `format=` can address — the default
x/y/colour/size rows, the fields listed in `fields=`, the placeholders in
`title=`, and a band's title and series rows — in both modes
(`js/src/52_tooltip.ts`, `_formatTooltipValue`). Composition-specific readouts
keep their own text and are not `format=`-driven: sankey flow and node totals,
funnel stage rows, and a categorical colour label, which is a category name
rather than a value.

- An authored `format=` always wins. A **strftime pattern** (a `%` followed by
  one of `YmdHMSbB`, the tokens `fmtTimeSpec` replaces) formats a time-kinded
  value; anything else is the numeric spec. The test is the token, not the `%`,
  so `format={"yes": ".0%"}` still means percent and `format={"time": ",.0f"}`
  still means "epoch milliseconds, as a number".
- `format=` and `labels=` are keyed by the author's **column names**, but rows
  are keyed by **channel** — a table-backed datetime reaches the row as `x`.
  Both keys resolve: the channel key first, then the column bound to that
  channel **on the trace supplying the value**, read from the `sources` map
  the payload already carries. A field copied from another series uses that
  supplier's channel, bound axis, visible span and sampling, including in
  title templates and band rows. Two series binding different columns to `y` therefore keep
  their own formats. Before this, a format keyed by the column name was
  accepted, shipped, and then silently ignored by every path that looks a value
  up by channel — the band title among them.
- A time value with nothing authored on it resolves a pattern rather than
  falling through to the ISO stamp: the **axis's own strftime `format=`**
  first, so a tooltip and the tick labels under it read alike, then a default
  resolved from the **visible span** and the hovered series' **own sampling**.
  Only a strftime axis format is inherited — a numeric one on a time axis is
  not a pattern this value can be read through — and only a position channel
  has an axis to inherit from. Colour and size have none, and never reach this
  path at all: their values ship with no kind, so they are read as numbers and
  a `format=` on them is the numeric spec.

  The pattern is **composed** from two independent answers, never traded off
  one against the other. The span answers how much CONTEXT the value carries
  — whether the year, the date, or neither belongs on it — and sets a baseline
  clock:

  | span in view | date part | clock |
  | --- | --- | --- |
  | ≥ 28 d | `%b %d, %Y` | none |
  | ≥ 1 min | `%b %d` | `%H:%M` |
  | ≥ 1 s | none | `%H:%M:%S` |
  | < 1 s | — | none — the ISO stamp stays, as it is the only form carrying ms |

  The hovered series' sampling then answers how much PRECISION the clock must
  keep, and can only sharpen it: the clock is the finer of the span's and the
  coarsest unit that still separates samples a `resolution` apart — `%H:%M`
  from a minute up, `%H:%M:%S` from a second up, and finer than a second there
  is no strftime token, so the ISO stamp stays. `resolution` is the gap
  between the hovered point and its nearest distinct neighbours (duplicate
  timestamps do not count as a zero-width interval; `_tooltipTimeResolution`,
  `js/src/52_tooltip.ts`). Every call site carries the hovered row, a band's
  title and series rows included, so that gap is normally the row's own; a
  context that reaches the formatter without a row index falls back to the
  column's mean spacing, exact for the regular series this matters for.

  A tooltip names ONE point, and a pattern that prints the same string for a
  point and the one beside it names none: ten-second samples in a three-minute
  window share a minute, hourly samples in a month-wide one share a date, and
  the span alone cannot know it, because a span says nothing about how close
  the samples are. The unit comparison is `>=`, so a gap that equals a unit is
  separated by it — daily samples already differ in date, and a month-wide
  window of them is not given a clock it has no use for.

  Composing the two is what keeps them independent. Resolving instead by
  walking down a ladder of whole patterns buys the precision by dropping the
  date: per-second samples in a month-wide window land on `%H:%M:%S` and name
  no day at all. Composed, they read `%b %d, %Y, %H:%M:%S`.

  The floor is the resolved default's alone. An authored pattern is used as
  written, and so is one inherited from the axis — that inheritance exists so
  a tooltip and the ticks under it read alike, which a silent sharpening would
  undo. `x_axis(format="%H:%M")` over ten-second samples therefore does
  collapse neighbouring points, and the answer is to author `%H:%M:%S`.

  The span is the hovered trace's own x/y axis range, so a secondary axis
  formats by its own view (`defaultTimeFormat`, `js/src/30_ticks.ts`).
- `format=` alone is enough. It used to reach values only alongside `fields=`
  or `title=`, because an otherwise-empty tooltip short-circuited to the
  default rows before formats were read.
- Formatting is live-only, like the tooltips themselves; static exports are
  unaffected, and the token set is `fmtTimeSpec`'s, shared with axis labels and
  mirrored in `python/xy/_svg.py`.

Covered by `tests/test_tooltip_time_format.py`.

## 8. Unconditional behavior

Not configurable through any switch: tooltip rendering and the kernel `pick`
round-trip on hover; keyboard point traversal and the live-region readout;
following a mark `href` (§11 — the author opts in per mark, not per chart);
lasso vertex editing on an existing lasso; selection overlay rendering;
modebar presence (subject only to the fit check); and view clamping to axis
bounds. Everything in the §2 and §2.1 tables is configurable; nothing else is.

## 9. Legend hover emphasis

Hovering a legend row emphasizes the series it stands for: every other
series drops to 20% of its computed opacity (`LEGEND_DIM_OPACITY`,
`50_chartview.ts`), the other rows in the same legend box fade to 40%
(`LEGEND_DIM_ROW`), and both restore on pointer-leave. Purely client-side —
no kernel message, no view change — and the redraw runs with `keepPick`
because only the color pass changes (dossier §17).

Gating: `xy.legend(highlight=False)`. This is legend chrome, not an
`interaction_config` switch: it rides `legend.highlight` in the spec's legend
options, is **on by default**, and only the opt-out (`false`) crosses the
wire. Hard-disabled rows: entries of `extra_legends` (manual Legend artists
carry no trace linkage) are always inert.

Mechanics per entry kind:

- **Named / constant-color rows** emphasize their one backing trace via a
  per-trace `_legendDim` factor folded into every mark family's opacity
  uniform (points, simple points, lines, segments, areas, rects, bars,
  meshes, heatmaps — and whole density-tier traces through `_drawDensity`'s
  uniform).
- **Continuous (gradient) rows** may back *several* traces: identical
  unnamed encodings (same label, same colormap) collapse into one row, and
  hovering it emphasizes all of them.
- **Categorical rows** emphasize one category: the trace keeps full opacity
  and swaps its palette LUT for a variant whose other entries are blended
  toward `--chart-bg`. RGB-blend, not alpha: the mark shaders read
  `texture(u_lut, …).rgb` and force alpha to 1, so an alpha fade would be a
  silent no-op. The original LUT is restored on leave. An aggregated
  density plane cannot dim sibling categories *exactly* (one texture,
  §28), but its mean-color cells carry the categories' own drawn colors,
  so the LUT-dim rule applies at CELL granularity: each occupied cell is
  classified by nearest palette color, sibling-class cells blend toward
  the background by the same factor, the hovered category's cells keep
  their full color, and cell alpha (the physical compositing of the
  cell's own points, LOD doc §2) is untouched. Mixed boundary cells dim
  by their nearest class — the recorded (§28) approximation of the exact
  per-point dim. The retained sample overlay dims its sibling points
  through the same palette LUT. All of it restores on leave (the dimmed
  plane is a temporary texture; the original is put back), and the whole
  trace still dims when some other row is hovered.

Legend entry labels (same build, `_buildLegend`): a continuous row is titled
by `t.name`, else the encoding's declarative `color.label` (the
`color="column"` idiom, attached by `Chart.figure()` to
`ColorChannel.label`). There is no generic fallback: a trace with neither a
name nor a label contributes no legend row, and a chart whose traces are all
unnamed renders no legend box — the same rule the static SVG/raster exports
follow (name-bearing entries only). Exports additionally have no hover state;
this section is live-client behavior.

Click-to-toggle (hiding a series) is a separate contract: §10.

## 10. Legend click-to-toggle

Clicking a legend row hides — click again, shows — what the row stands for.
This is the first shipped §34 filter predicate: a hidden series is out of
*every* pipeline (drawing, picking, selections, decimation, aggregation),
not merely transparent. Gating: `xy.legend(toggle=False)`; on by default,
opt-out only on the wire. `extra_legends` rows stay inert (no trace
linkage). A toggled-off row fades (35%, grayscale, `data-xy-legend-off`
attribute for author styling) and is inert for §9 hover emphasis. The DOM
event `xy:legendtoggle` fires with `{name, hidden, traces, category?}`.

**Double-click isolate** (Plotly's `legenddoubleclick` model). Double-clicking
a linked row shows only that entry — every other linked row, across all
legend boxes, goes hidden; double-clicking the row that is already the only
one showing restores every entry. Gating: `xy.legend(isolate=False)`, same
default-on, opt-out-only wire rule, and independent of `toggle`: with
`toggle=False` single clicks are inert while double-click still isolates.
Single clicks commit immediately — there is no Plotly-style 300 ms
disambiguation delay — so the gesture's first click has already toggled the
row when `dblclick` fires; the client ignores the second click of the burst
(`event.detail >= 2`) and decides isolate-vs-restore against the
*pre-gesture* state, so the end state is exactly what a fresh isolate
produces. The transient first-click frame is the recorded cost of keeping
single clicks instant. Each row that changes goes through the ordinary
toggle path — one `xy:legendtoggle` per row, and one `legend_toggle`
message per backing trace (a continuous row that stands for several traces
ships one per trace; a category row ships one) — and category re-filtering
(below) runs once per affected trace after the whole batch. One
`xy:legendisolate {name, isolated, traces, category?}` then names the
gesture. It does not fire when the gesture changed nothing, where with
`toggle=True` the first click counts: double-clicking a hidden row while
every other row is hidden shows it on the first press, leaves the isolate
pass nothing to change, and still fires `xy:legendisolate` with `isolated:
true`, because the gesture's outcome is that isolate. The second
press of a double-click is `preventDefault`ed on `mousedown` so the label
text is not selected; single presses keep native focus and selection rules.
A linked row with either gesture enabled is a focusable `role="button"`
(`tabindex="0"`, `aria-pressed` tracking shown/hidden): Enter or Space is
the click (toggle, when enabled) and Shift+Enter or Shift+Space is the
double-click (isolate, when enabled). The keyboard isolate has no preceding
toggle, so it decides isolate-vs-restore against the current state. Focus
moving into the chart root wakes a released (governed-fallback) chart the
same way pointer entry does, and a keyboard activation on an already-focused
row starts the same recovery, so the action is drawn, not snapshotted.
An automatic legend (`loc="best"`) is held in place for 700 ms after any
legend click while isolation is enabled (`_holdBestLegends`; with
`isolate=False` there is no second press to protect, so single clicks
re-score at once): the first press's toggle can hand a newly
shown series the legend's corner, and a box re-scored between the presses
slid out from under the second one, which missed the row, so `dblclick`
never fired and the row stayed toggled instead of isolated. Scoring stays
dirty through the hold and runs once when it lapses, so a single click's
relocation is delayed by the same 700 ms, never lost
(`tests/test_legend_toggle.py::test_browser_best_legend_holds_still_through_a_double_click`).

**State sync.** Every toggle sends `legend_toggle {trace, category?,
hidden}` — fire-and-forget, no reply. The kernel records `Trace.hidden` /
`Trace.hidden_categories`; from then on `select`/`select_polygon` exclude
hidden rows, `decimate_view` skips hidden traces, and `density_view`
narrows rows before any aggregation. Malformed toggles (unknown category,
non-bool hidden) are dropped without mutating state.

**Per entry kind:**

- **Whole-trace rows** (named / constant / continuous — a deduped
  continuous row hides *all* its backing traces): pure client hide. Vertex
  buffers and density grids are per-trace, so nothing needs re-aggregation;
  the trace skips the draw loop, the pick pass, and the reduction badges.
- **Category rows on a direct-tier trace**: the client re-filters its
  vertex buffers from the CPU columns retained at build — 0 wire bytes
  (§37's filter-toggle row). Per-point style/stroke buffers, which keep no
  CPU copy, are read back once (`getBufferSubData`) and cached. `_visMap`
  translates drawn vertices back to shipped rows so hover readouts and
  kernel picks stay exact; `_visInv` maps the kernel's shipped-space
  selection indices onto the filtered buffers.
- **Category rows on a density-tier trace** (the rows exist because the
  first-paint density entry ships a slim categorical `color` spec —
  categories + palette, no per-point buffer; wire-protocol doc): local
  aggregates were computed unfiltered and are stale under the predicate
  (§34) — worse, a cached window that still "covers" the view would elide
  the kernel request entirely, and so would the *standing home aggregate*
  at an unzoomed view. The client drops its density and point-window
  caches, filters the retained sample overlays locally (the pre-reply
  frame stops showing the category immediately), marks the trace
  **filter-dirty** — request planning skips aggregate-stands elision until
  a reply stamped with the current hidden set lands an *aggregate*; a
  stamped points-mode reply (masked drill) is admitted but leaves the flag
  set, since it bins no grid under the mask and the standing aggregate is
  still the previous predicate's — and re-requests
  through the normal `density_view` path. Density textures are keyed by
  the hidden set they were binned under: the display stands-rule (T13
  facts-only landing) holds only between same-key textures, so a reply
  carrying a different key repaints the standing surface — in either
  direction, mask applied or lifted. The T13 duplicate-request memo carries
  the same key: a sub-texel twin window under a different hidden set is a
  new request, never an answered duplicate. The kernel bypasses the unfiltered pyramid (the
  §34 point: static aggregates are wrong under any dynamic predicate),
  re-bins the visible rows (Tier B), tags the reply's `binning` with
  `-masked`, and stamps it with `filter: {hidden_categories}`. The client
  compares that stamp against its current hidden set and drops
  stale-predicate replies; drills ship only visible rows with canonical
  `shipped_sel`.

**Accessibility compatibility exception.** Legend-hidden ordinary point-series
rows remain in keyboard traversal in their full retained CPU order, so a screen
reader can still inspect them and the announced `Point N of total` denominator
does not change under a visual toggle. Funnel `stageNav` is geometry-semantic:
it follows the currently visible stage/category geometry, and a whole hidden
funnel contributes no stages to that walk.

**Deliberate limits (recorded, not silent — §28):** toggles never rescale
axes (the view is the user's; Fit Data is the re-fit tool). Toggle state
does not enter durable view state or gesture history yet — a context-loss
restore re-applies it from the live view object, but a full page reload
starts all-visible. On a kernel-less standalone page, whole-trace and
direct-tier category toggles are exact; a density-tier category toggle
filters the sample overlays but the standalone worker's re-binned grid is
not masked — kernel-connected sessions are exact.

## 11. Mark identity, links, accessible names, and text columns

A chart that replaces hand-built HTML bars must let each bar say *which
thing* it is: to the app (click/hover events), to the browser (a link), to a
screen reader (an accessible name), and to the tooltip (arbitrary text). The
per-row options below live on `xy.scatter`, `xy.bar`, and `xy.column`; `key=`
is accepted by the marks whose constructors take it — `scatter`, `line`,
`area`, `error_band`, `errorbar`, `funnel`, `bar`, and `column`. Implementation: `python/xy/_mark_rows.py` (validation and
conversion), `components._apply_mark_row_metadata` (resolution against
`data=`), `interaction._with_row_identity` (exact pick),
`_payload._ship_row_text` (wire), `js/src/53_interaction.ts` (links,
activation, traversal), `js/src/52_tooltip.ts` (text columns, footer, live
region).

### 11.1 Row values

Every option takes a column name resolved from `data=` or a sequence with one
value per row. A mark that emits several series (a grouped, stacked or
normalized bar with matrix `y`) also accepts one sequence per series, so each
segment can carry its own value; a 1-D value is shared by every series. Any
other length is a build-time `ValueError`. Facet charts subset these
options' columns per panel; raw per-row sequences are refused there, like
every other per-row channel (`_FACET_CHANNEL_PROPS`).

### 11.2 Event identity: `key`, `series`, `fields`

The exact pick (`interaction.row_dict`) gains three optional fields, absent
when the mark does not declare them so existing payloads keep their shape:

- `key` — the author's `key=` value for the row, JSON-safe (NumPy scalars
  unwrap, `datetime64` of any unit and datetimes become ISO strings, missing
  values become `None`). Cartesian line, area and error-band marks sort rows
  by x at ingest; keys are reordered the same way so `key` always names the
  drawn row. Polar line-likes keep the authored track order, and so do their
  keys. Stacked segments share their category's key.
- `series` — the trace name, which tells a stacked segment's series apart.
- `fields` — `{column: value}` for each column named by `event_fields=`.

`key`/`event_fields` never cross the wire: the kernel holds them and attaches
them to the `pick` reply — grid (heatmap) picks included — so they reach
`on_click`/`on_hover`, the Reflex envelopes, and `Selection.rows()`
projections, but not kernel-less standalone HTML. An aggregated density
surface has no rows to identify; once it drills into points, every exact pick
carries the identity again. Bars record `shipped_sel` like scatter, so a pick after a
dropped NaN segment (§19) still resolves to the right canonical row and key.
Before the first payload build, picks use the same rectangle filter. Arrow
table keys preserve row order across chunks.

### 11.3 Links: `href=`, `href_target=`

A mark with an `href` is a link. A pointer click on it, or Enter/Space while
keyboard traversal has focused it, opens the URL after the `xy:click`
event and kernel `click` message (when `click` is on). Links work with the
`click` switch off and without a kernel — standalone HTML included — because
the URLs ship on the trace. `href_target="_blank"` (default) calls
`window.open(url, "_blank", "noopener,noreferrer")`; `"_self"` navigates the
page, and Ctrl/Cmd forces a new tab as on an ordinary link. Hovering a linked
mark sets `data-xy-link` on the canvas, which the defeatable canvas stylesheet
maps to `cursor: pointer`. `None` (or an empty string) leaves a row unlinked.

Only `http`, `https`, `mailto`, `tel` and scheme-less (relative, `#`, `?`)
URLs are accepted. Python refuses any other explicit scheme at build, after
removing the whitespace/control characters browsers ignore inside a scheme
(`"java\tscript:"` is `javascript:`); the client re-runs the same check
before navigating, so an edited HTML export cannot smuggle one through.

### 11.4 Accessible names and keyboard activation: `aria_label=`

Keyboard traversal (§5) walks bars as well as points and funnel stages, in
series-then-category order. Both bar payload forms are walked: compact bars
(`trace.bar`) and full rectangles (unequal widths ship four edge columns);
focus sits at the middle of the bar's value end either way; a legend-hidden bar series leaves the
walk, as a hidden funnel does (bars are geometry, not samples — the §10
point-series exception does not apply). The live region announces
`"Bar N of total. <name>"` where `<name>` is the row's `aria_label` when set,
else the tooltip text, and appends `". Link"` when the mark has an `href`.
`xy.tooltip(show=False)` hides only the visual tooltip; the live region still
announces. Enter/Space on the focused mark activates it exactly like a click.
With the `click` interaction on, it dispatches `xy:click`, whose detail
carries the focused row's own data-space `x`/`y` on its own axes (as its
tooltip reads them), exact even when the row lies outside the current view,
and sends the kernel `click` message with that point's `screen` and the key's
`modifiers` (the Reflex wrapper prefers them over any earlier pointer click).
With `click` off, a mark with an `href` only follows its link and emits no
event, as a pointer click does.

### 11.5 Tooltip text columns and footer

`xy.tooltip(fields=…)` (and `{…}` placeholders in `title=`/`footer=`) may
name any column of a scatter, bar or column mark's `data=`, not only the
columns bound to x/y/color/size. Every named column that no mark of the
chart binds to a tooltip channel (x, y, a color or size column, a heatmap's
`z`; a literal CSS color is not a column) ships as text on the traces of each such mark whose
`data=` contains it (`row_text`). A column another layer plots is left out:
that layer's own hover already reads it, and copying it onto every layer of a
shared-data chart would change their readouts and format every row in Python. Line-like marks sort and decimate
their rows, so per-row text could not stay aligned with what they draw; they
keep channel-bound fields only. Columns named `trace`, `index`, `series`,
`key` or `fields` are never shipped: the first two identify the hovered row,
and the exact pick attaches the last three as mark identity, so text under
those names would change once the kernel's row arrived. Tooltip text columns
are optional lookups: a Reflex plan does not record them as required
bindings, and a chart whose data lacks one simply omits it. Built-in row
metadata (`href`, `aria_label`, `event_fields`, tooltip text, labels) applies
to built-in marks only; a plugin mark's options stay the plugin's own. Strings ship verbatim; numbers are formatted in Python
with the field's `format=` number spec (the same grammar, `_svg._fmt_number_spec`)
or plain text, so the readout is identical with or without a kernel. The
client copies them onto the local row and the exact reply keeps them; every
value is inserted with `textContent`, never parsed as markup.

`xy.tooltip(footer=…)` adds one last line, with the same `{field}` template
as `title`, in the new `tooltip_footer` DOM slot (muted by the defeatable
default stylesheet). It also closes a shared-axis band tooltip (§7.3), resolved
against the band's first row.

### 11.6 Wire shape and tiers

Direct-tier scatter, bar, column and rectangle traces carry, only when set:
`href` and `aria_label` (string-or-null arrays, one per shipped mark),
`href_target`, and `row_text` (`{column: [string|null, …]}`). They are short
author strings, so they ride the JSON spec — never numbers (§29) — indexed by
shipped mark (NaN rows dropped, §19). A density-tier scatter has no marks to
carry them, so a scatter with any of them keeps direct draw up to the
per-point-channel ceiling (`DIRECT_SOFT_CEILING`), like per-point style
channels; beyond it the density grid drops them and every drilled point
window ships its subset's values again (`_drill_points`; the client stores
them on the drilled window's trace) — recorded in dossier §28. A streaming
`append` gives its new rows no link, name, key, text or event fields (`None`),
keeping every list aligned with the canonical rows.
The fields are additive and the protocol stays at 15: a cached client that
ignores them draws the same scene and only forgoes links, names and the extra
tooltip lines (wire-protocol §7).

Regression coverage: `tests/test_mark_identity.py` (build contract, static
renders, and headless-browser probes that click and hover vertical,
horizontal, stacked and normalized bars through `channel.handle_message` —
the dispatcher `reflex_xy` uses — plus links, keyboard activation and tooltip
text without a kernel), `tests/reflex_socket_connection.cjs` (the
`XYChart.jsx` envelope), and the bar card in `scripts/reflex_ws_smoke.py`
(a running Reflex app).
