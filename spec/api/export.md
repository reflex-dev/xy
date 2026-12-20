# Static export

How a figure becomes bytes. One unified entry point across five image formats,
a deterministic engine choice, and a browser-free default path. The renderers
consume the same decimated wire payload the browser client consumes
(`build_payload`), so export is **screen-bounded**: source point count does not
enter the output size. Styling fidelity and the documented static-render
approximations live in [`styling.md`](styling.md); this document is the API and
routing contract.

## 1. Public surface

| Entry point | Location | Notes |
|---|---|---|
| `Figure.to_image(format="png", ...)` | `python/xy/_figure.py:1310` | bytes |
| `Figure.write_image(path, format=None, ...)` | `python/xy/_figure.py:1346` | atomic write, extension-inferred |
| `xy.export.to_image(fig, ...)` | `python/xy/export.py:1006` | the implementation both methods delegate to |
| `xy.export.write_image(fig, path, ...)` | `python/xy/export.py:1069` | |
| `xy.write_images(figs, paths, ...)` | `python/xy/export.py:533` | batch, §8 |
| `xy.export_config(...)` | `python/xy/components.py:2301` | declarative defaults, no I/O |
| `xy.Engine` | `python/xy/export.py:27` | §3 |

`to_image` / `write_image` are **methods**, not package-level functions:
`xy.__init__` re-exports only `Engine`, `export_config`, and `write_images`
from the export module. Reach the free functions as `xy.export.to_image(fig,
...)`.

`Chart` mirrors both methods (`components.py:3014`, `components.py:3054`) and
adds one behavior the `Figure` methods do not have: omitted
`width`/`height`/`scale`/`background`/`quality` fall back to the chart's
`export_config` via `_export_defaults` (`components.py:2981`). `FacetChart`
(`components.py:3740`, `components.py:3767`) and `FacetGrid` (`facets.py:354`,
`facets.py:430`) mirror the same format matrix but expose no `width`/`height`
and no `export_config` defaulting — grid geometry is fixed by its panels.

Legacy per-format surfaces remain: `to_html` (interactive standalone document),
`Figure.to_png` (`engine=Engine.default` by default), `_svg.to_svg` (carries
`id_prefix=` for composing several exports into one document). `to_png` routes
through `_png_engine`, which has no `auto` case — it maps any `Engine` that is
not `Engine.default` to the browser, so `Engine.auto` there means Chromium, not
"choose". Use `to_image` when you want the `auto` policy.

`ExportConfig` is pure description. Beyond seeding the Python defaults above it
governs the client modebar's download menu (formats and order, filename
basename); `pdf` and `html` are accepted in `formats=` but are Python-side only
and are skipped in the browser menu (`js/src/53_interaction.ts:1020-1038`, where
`EXPORT_ITEMS` enumerates only png/jpeg/webp/svg/csv and the build loop drops any
configured name with no entry). With no `export` spec the menu falls back to
`["png", "svg", "csv"]`; an explicit empty list hides the download items.

There is no Reflex-side export API. `python/reflex_xy/` renders without a kernel in
the browser; export runs on the composed chart object in Python.

All path writers, including HTML/SVG and facet exports, use the atomic-write
and permission contract in [§8](#8-batch-export).

## 2. Formats and backends

`IMAGE_FORMATS = ("png", "jpeg", "webp", "svg", "pdf")`, with `jpg` aliased to
`jpeg`. HTML is deliberately not an image format: `to_image("html")` raises,
while `write_image("chart.html")` routes to `to_html`, rejecting every
raster-only option that was passed non-default.

| Format | Native backend | Chromium backend |
|---|---|---|
| PNG | `_raster.to_png` → Rust rasterizer (`src/raster.rs`), encoded by the fused Rust path or `_png.encode` | `Page.captureScreenshot` |
| JPEG | `_raster.to_rgba` → `_jpeg.encode` (pure numpy/stdlib baseline JFIF, 4:4:4) | `Page.captureScreenshot` |
| WebP | `_raster.to_rgba` → `_webp.encode` (pure numpy/stdlib VP8L, **lossless only**) | `Page.captureScreenshot` (lossy) |
| SVG | `_svg.to_svg` (pure Python renderer over the wire payload) | none — SVG is native-only |
| PDF | `_svg.to_svg` → `_pdf.svg_to_pdf` (closed SVG subset → single-page vector PDF) | `Page.printToPDF` |

`_png.encode` auto-selects an indexed-palette PNG (color type 3 + `tRNS`) when
the image has ≤256 distinct RGBA colors. `optimize=True` selects this
size-oriented path; `optimize=False` (default) takes the fused Rust encode.

The raster exporters build their payload through the private
`Figure._build_raster_payload`, which sets `point_overlay=False`: a density
trace ships its grid without the retained real-point sample
(`DENSITY_SAMPLE_TARGET`). This is not a rendering choice — `_raster._emit_grid`
draws density traces from the grid alone and never reads `density["sample"]`, so
the overlay was an O(N) sampling pass and two gathers whose result no pixel
consumed. Raster output is byte-identical with and without it. The omission is
recorded as `density["overlay_omitted"] = "static_raster"` so a raster payload
still explains itself (§28); the `rows_exceed_u32` reason takes precedence when
both apply. The public
`build_payload`/`build_payload_split` still ship the overlay: the browser client
(`js/src/50_chartview.ts`) and the SVG renderer's payload path both go through
them, and the client *does* draw it (T9).

`_pdf.py` accepts only the SVG that `_svg.py` emits and raises
`ValueError("unsupported SVG feature: ...")` on anything else, so generator
drift fails loudly rather than rendering wrong. Text stays text: the base-14
fonts in WinAnsiEncoding (`?` for out-of-range characters), with the face
chosen from the SVG text attributes as §9 describes — the writer embeds no
fonts, so `font-family` is a substitution onto Helvetica, Times or Courier,
never the browser's face. Density and heatmap layers embed as bounded rasters.

Text content is sanitized once, in the SVG writer. `_svg.escape` (and
`_escape_attr` for attribute values) drops the code points XML 1.0 §2.2 cannot
carry — the C0 controls other than tab, newline and carriage return, the
surrogates, and U+FFFE/U+FFFF — so a legend name or tick label such as
`"a\x01b"` exports as `ab` in SVG and PDF instead of producing a document no
XML parser accepts (no character reference can represent them either). They
are dropped rather than replaced with U+FFFD because a browser paints a control
character as nothing, so the vector text stays visually in step with the HTML
and PNG paths, which are not XML and carry the byte through unchanged. Every
raw text sink in the writer routes through those two helpers, and
`tests/test_export_text_safety.py` pins the rule at the helper, at the original
repros, and across the whole C0 table.

`quality` (1–100, default 90) applies to JPEG and to **Chromium** WebP.
Requesting `quality` for native WebP is an error, not a silent no-op — the
native encoder is lossless by policy (`_validated_quality`).

## 3. Engine selection

```
Engine.auto      # default for to_image/write_image/write_images
Engine.default   # native (browser-free)
Engine.chromium  # installed Chrome/Chromium/Edge/chrome-headless-shell
```

`_resolve_image_engine` (`export.py:800`) resolves to `"native"` or `"browser"`:

- `auto` → **native for every format**. Every format is natively supported, so
  the browser-free path is always the fast path. Size, point count, and trace
  count do not enter this decision.
- `auto` + `custom_css is not None` → **browser**. Utility-class CSS needs a
  real cascade; the native renderers have no CSS engine.
- `native` + `custom_css` → `ValueError`.
- `browser` + `svg` → `ValueError` (a screenshot cannot produce vector SVG).
- Deprecated string values `"native"`, `"chromium"`, `"browser"` still resolve,
  with a `DeprecationWarning` (`_png_engine`).

Browser discovery (`find_browser`) searches `XY_BROWSER`, the legacy
`XY_CHROMIUM`, `PATH` over nine known executable names, then platform install
locations. An explicit non-`"auto"` value is treated as a path or executable
name and is never silently replaced with a different browser. With no browser
found, browser-resolved export raises `RuntimeError` naming `XY_BROWSER` — it
does **not** fall back to native, because the caller asked for browser fidelity
(or passed `custom_css`, which native cannot honor).

## 4. Determinism

Native export is deterministic: `to_image(fig, fmt) == to_image(fig, fmt)` for
all five formats (`tests/test_image_export.py:80`). No wall-clock stamps enter
any output — `_svg.py`'s `datetime` use is time-axis tick math on data values in
UTC, and `_pdf.py` writes no timestamps or generated ids, with stable object
numbering and a byte-accurate xref table.

Browser export is deterministic only to the extent the browser is. `gl="software"`
(the default) pins SwiftShader so rasterization does not depend on the host GPU;
`gl="hardware"` trades that for speed on large direct-mode payloads.

## 5. Dimensions and scale

`_export_dimensions` resolves `width`/`height` from the explicit arguments, else
the figure's own integer size, else `800×500` — a fluid `"100%"` figure has no
concrete size, and a raster needs one. Values must be positive integer pixel
counts.

`scale` is the device-pixel ratio for raster output (default `2.0`): native
rasters multiply canvas pixels, Chromium sets `deviceScaleFactor`. It is ignored
by SVG and PDF, which are resolution-independent — `render_pdf` pins
`deviceScaleFactor: 1.0` and maps the CSS pixel box at 96 px/in ↔ 72 pt/in.

## 6. Background, and the theme-parity gap

`_validated_background` is the shared policy. `None`/`"auto"` keeps each
renderer's default backdrop — opaque white for raster and browser output,
transparent for SVG and PDF. A CSS color (validated against a conservative
`<color>` shape that cannot escape the declaration it is interpolated into)
paints one backdrop consistently across formats. `"transparent"` is valid
wherever alpha exists and is **rejected for JPEG**, which has no alpha channel,
rather than silently flattened.

An explicit background replaces the *entire* painted backdrop — canvas underlay,
`theme(background=)` figure patch, and the `--chart-bg` plot fill — so the
requested color is what shows regardless of chart theme
(`_svg.apply_export_background`, mirrored for browser capture by
`_background_css`, which needs `!important` to beat the root's inline theme
style).

**Open gap: screen/export theme parity.** Kernel-side export resolves color
tokens statically from `spec["dom"]["style"]` — the tokens the chart declared in
Python (`_svg._resolve_static_css_vars`). The live client instead reads
*computed* CSS off the chart root (`readTheme`, `js/src/20_theme.ts:51`) and
re-reads it on scheme change or a class mutation via `refreshTheme()`
(`js/src/50_chartview.ts:476-482`); `data-theme` and inline-style changes are
observed as well. That refresh is **local to the browser**: no
theme snapshot ever travels back. The eight client→kernel request types are
enumerated exhaustively in [wire-protocol.md](../design/wire-protocol.md) §2, and
their fields are view geometry, screen dimensions, trace/vertex indices,
sequence counters, and a `source` label. None of them carries style.

The consequence is concrete. When a theme comes from the host page (an app
stylesheet, a `.dark` class on an ancestor, a `prefers-color-scheme` flip) the
kernel does not know about it, and `fig.to_image(...)` exports the Python-declared
theme, not what the user is looking at. Themes declared through `xy.theme(...)`
or the chart's own `style` do export faithfully, and the *client-side* modebar
download does match the screen — it snapshots the computed `--chart-*` tokens
(`styling.md` § Standalone HTML). Do not read the client-side match as
end-to-end parity: the two download paths can disagree on the same chart.

Closing this requires a theme snapshot on the comm channel and a bump of the
message contract; nothing in the current protocol carries it.

## 7. The `--no-sandbox` auto-fallback

Chromium launches sandboxed by default. Both browser paths silently downgrade on
failure:

- `html_to_png` (`export.py:509-526`): if the sandboxed run produces no
  screenshot, it rebuilds the argv with `--no-sandbox` inserted and re-runs
  before raising. The final error reports both attempts.
- `_browser_session` (`export.py:926-931`): retries
  `ChromiumSession(..., sandbox=False)` on `ChromiumError`.

So `--no-sandbox` can appear without the caller requesting it, on input that
`html_to_png` accepts as arbitrary HTML. This is a known, accepted residual risk
taken to keep CI and container rasterization working where the sandbox cannot
initialize — see [XY-SEC-2026-03 and its 2026-07-20 status
note](../process/security-audit-2026-07-06.md#status-as-of-2026-07-20-xy-sec-2026-03). The
pending follow-up is to make the fallback opt-in, or at minimum warn, so a
sandbox loss is observable. `sandbox=False` remains the explicit escape hatch
for trusted HTML.

## 8. Batch export

`write_images(figs, paths, ...)` exports many figures — mixed formats included —
through one amortized pipeline. Per-file format comes from the path extension,
or from `formats=` (one string for all, or one per path). `figures=`/`files=`
are keyword aliases for the positional pair, and composed charts (anything with
a `.figure()`) are accepted directly, with their `export_config` defaults
filling that chart's omitted options.

Two properties are the point of the API:

- **Plan-then-write.** The whole plan — engine resolution, quality, background,
  per-chart defaults — is resolved before any I/O, so a bad argument fails the
  batch up front instead of after a partial export.
- **One browser.** Every browser-resolved file in the batch shares a single
  persistent `ChromiumSession` over CDP (`_chromium.py`) instead of paying
  browser startup per figure. The session is opened lazily on the first
  browser-resolved file and closed in a `finally`. Native files never launch a
  browser at all.

Writes are atomic per file (same-directory temp file, fsync, `os.replace`), so a
reader never observes a partial image. The temp file stays owner-only while it
is written; just before the replace it takes the mode a plain `open(path, "w")`
would leave (an existing file's permission bits, or for a new file `0o666`
filtered by the umask or the directory's default ACL), so exports are not left
owner-only. POSIX replacements preserve the existing group before enabling its
permission bits; on Linux they also retain the existing access ACL instead of
gaining the directory's inherited named-user/group entries. Missing ACLs and
unsupported ACL operations (`ENODATA`, `ENOTSUP`/`EOPNOTSUPP`) count as no ACL;
these filesystems still receive their ordinary permission bits. If determining or
applying the group, ACL, or mode fails, the export is still published with its
private temporary-file permissions. Special setuid/setgid/sticky bits are not
restored. Windows retains the previous atomic-write behavior without applying
POSIX modes. Failure mid-batch is not transactional: files already written stay
on disk. The return value is the list of written byte strings, in input order.
## 9. What styling survives which export path

XY has five styling mechanisms (`spec/api/styling.md` § The five ways to style)
and three rendering families. They do not intersect uniformly, and until this
section existed the gaps were discoverable only by exporting and looking. An
undocumented asymmetry reads as a bug; a documented one is a contract.

The families are **browser** (standalone HTML, the notebook iframe, the widget,
the Reflex adapter, and Chromium capture, which screenshots the same document),
**native raster** (`_raster.render_raster` → PNG/JPEG/WebP), and **native
vector** (`_svg.to_svg`, and `_pdf.svg_to_pdf` on top of it).

| Mechanism | Browser | Native raster | Native vector | Enforcement |
| --- | --- | --- | --- | --- |
| `style={...}` on a mark | yes | yes | yes | validated CSS subset, `styles.compile_mark_style` |
| `style={...}` on an axis | yes | yes | yes | validated vocabulary, `styles.compile_axis_style` |
| `style={...}` on the chart (token bag) | yes | yes | yes | `spec["dom"]["style"]`, read at `_svg.py:767,1481` and `_raster.py:662` |
| `styles={slot: {...}}` (per-slot inline) | yes, all 50 slots | text subset, 9 slots | text subset, 9 slots | `_svg.STATIC_STYLED_SLOTS`; the rest is live-only chrome |
| `class_names={slot: "..."}` | yes, all 50 slots | **dropped** | **dropped** | silent — the SVG writer emits no `class` at all |
| `custom_css="..."` | yes (HTML + Chromium capture) | **raises** | **raises** | `_resolve_image_engine`, `export.py:812` |
| `xy.legend(style=...)` | yes | 6 keys | 6 keys | merged with the slot and the theme token before the writers see it |
| `xy.colorbar(style=...)` | yes | **dropped** | **dropped** | no native channel; use `styles={"colorbar_title"/"colorbar_tick": ...}` |

### Why two of those rows are silent, and why that is the right default

`custom_css` raises because it is an author stylesheet: there is no honest
partial application of it, and the caller can switch to `Engine.chromium` in one
edit. The message says so. SVG rejects it for *every* engine, because a browser
screenshot cannot produce vector output — that row is a hard "never", not a
default.

`class_names` is dropped rather than raising, because raising would break every
native export of a chart that carries Tailwind classes for its live view, which
is the normal way to use both surfaces together. A class name is also the one
surface a file genuinely cannot honor: it selects a rule out of a stylesheet,
and an exported file has no stylesheet to select from.

### Which per-slot styles reach a file, and why only those

A slot reaches the native writers when it names chrome a static file actually
contains. `_svg.STATIC_STYLED_SLOTS` is that list: `title`, `axis_title`,
`tick_label`, `legend`, `legend_title`, `legend_label`, `colorbar`,
`colorbar_title`, and `colorbar_tick`. The remaining slots are live-only chrome
— `tooltip*`, `modebar*`, `crosshair_*`, `selection`, `badge*` — or containers
with no painted text of their own; there is nothing in a PNG for them to style.

Within a supported slot the writers read a property subset, not a cascade:
`font-size`, `font-weight`, `font-style`, `font-family`, `letter-spacing`,
`opacity`, and the text paint (`fill`, or `color`). The native raster's atlas is
a single baked face, so it honors size and paint and leaves the typeface
properties to the vector writers — the one documented divergence, and
`tests/test_export_style_survival.py` pins it. A declaration outside the subset
stays browser-only.

### What PDF makes of the typeface properties

Before/after at `spec/assets/pdf-text-properties-before-after.png` (v0.0.7 raised; the rasterized PDF now shows an italic Times title with letter spacing, italic faded tick labels, and Courier axis titles).

`_pdf.svg_to_pdf` reads the SVG writer's `<text>` attributes and honors all
seven, but it embeds no fonts (stdlib + numpy only), so the typeface properties
are *mapped onto the base-14 set* rather than reproduced:

| SVG attribute | PDF |
| --- | --- |
| `font-family` | one of the three families in the table below; weight and style then pick one of its four faces |
| `font-weight` | ≥ 600 selects the bold face |
| `font-style` | `italic` and `oblique` (with or without an angle) select the italic/oblique face, `normal` the upright one; any other value is `unsupported SVG feature` |
| `letter-spacing` | the `Tc` character-spacing operator, in px like `Tf`. `normal`, a unitless px number, `px`, `em` (× the element's resolved font size) and `pt` (÷ 0.75) are read; the `text-anchor="middle"/"end"` offset counts the spacing after every character, the last included, as browsers do |
| `opacity` | multiplied into the text's ExtGState (`/ca`) together with `fill-opacity` and the paint's own alpha, exactly as for shapes |
| `font-size`, `fill` | as before |

The family is the first name in the CSS stack, walked in author order, that the
table recognises (`_pdf._FAMILY_MAP` is the code copy; keep the two in step). A
stack naming nothing in it resolves to Helvetica rather than raising: an
author's font preference is not generator drift, and refusing the export would
hide the whole chart behind an unavailable typeface.

| CSS name (case-insensitive, quotes ignored) | base-14 family | faces (regular, bold, italic, bold italic) |
| --- | --- | --- |
| `serif`, `ui-serif`, `Times`, `Times New Roman` | Times | Times-Roman, Times-Bold, Times-Italic, Times-BoldItalic |
| `monospace`, `ui-monospace`, `Courier`, `Courier New` | Courier | Courier, Courier-Bold, Courier-Oblique, Courier-BoldOblique |
| `sans-serif`, `ui-sans-serif`, `system-ui`, `Helvetica`, `Arial` — and anything unrecognised | Helvetica | Helvetica, Helvetica-Bold, Helvetica-Oblique, Helvetica-BoldOblique |

So `styles={"title": {"font-family": "Georgia"}}` yields Helvetica in the PDF
(Georgia is not in the table) while `"Georgia, serif"` yields Times — the
generic fallback is the author's own statement of what the face is. Anchoring
uses the selected face's AFM widths, so a right-aligned Courier tick column
lines up on Courier's metrics, not Helvetica's. The root `<svg font-family>`
(the system-ui stack) resolves through the same table, to Helvetica, so
unstyled output is unchanged. `tests/test_pdf_export.py` pins each row.

Where two surfaces name the same chrome, the narrower selector wins: an axis's
own `label_color` beats `styles={"axis_title": ...}`, which beats the
chart-wide default.

### The legend's three spellings

`styles={"legend": ...}`, `xy.legend(style=...)`, and the `--chart-legend-bg`
theme token all target the legend frame. They are merged into one declaration
block — token, then slot, then component, narrowest last — before either native
writer sees it (`_svg.legend_options_with_slot`), so spellings that agree in the
browser agree in a PNG. An explicit `background` paints **opaque**, matching the
browser's `background:var(--chart-legend-bg, …)`; `--xy-legend-frame-alpha`
remains the separate knob for the default grey frame.

## 10. Printing a page

Dashboards often make their PDF by printing the browser page rather than by
calling an exporter, so the live client owns print fidelity
(`js/src/58_print.ts`). The contract: every connected chart prints with its
marks, grid, title and annotations present and aligned with its DOM axes, at
the largest power-of-two scale (4×, 2× or 1×) its canvases fit under the
pixel budget and the GL viewport limit — sharper than the screen unless the
chart is very large.

**Mechanism.** Every `ChartView` registers with a per-window print registry on
construction (and leaves it on `destroy`). On `beforeprint` — and on the
`print` media query turning true, for engines that only flip the media; both
paths are idempotent — each live view re-lays out its canvases at a print
resolution and draws one frame synchronously. `afterprint` (or the media query
turning false) restores the screen `devicePixelRatio` and redraws.

| Rule | Why |
| --- | --- |
| Print resolution is the largest of **4×, 2×, 1×** whose full-size chrome canvas stays under 12 M pixels and whose width and height each fit `MAX_VIEWPORT_DIMS`; when none fits, the chart prints at its screen DPR without a re-layout. | Powers of two only: Chrome prints a canvas repainted after its last presented frame with a quantized scale unless its backing store is a power-of-two multiple of its CSS box — 3× put the plot ~1.6 % narrower than its axes on paper. 4× is ~384 dpi. |
| While printing, `draw()` paints synchronously instead of scheduling an animation frame. | The print media flips `prefers-color-scheme`; the resulting `refreshTheme()` re-lays out every canvas, and no animation frame runs before the print snapshot. Before this every chart printed blank. |
| `_applyLayout` writes a canvas backing-store size only when it changes. | A same-size write clears the canvas; a re-layout that keeps every size must not blank the last frame. |
| While printing, a 2D layer is emptied by stepping its width away and back (`freshSurface2d`), never by a whole-canvas `clearRect`, and the shared-host present composites `source-over` instead of `copy`. | Chrome prints such a canvas from its vector recording, where a whole-canvas clear (full `clearRect`, a same-size reset, or `copy`) becomes a clear-mask over everything painted *beneath* the element — the full-size annotation layer erased the grid and the plot. |
| A native (non-shared-host) WebGL canvas is additionally frozen into a 2D stand-in that refreshes after each synchronous print redraw. | Printing must not depend on drawing-buffer preservation. |
| A view whose context the governor released prints its existing 2D stand-in (screen resolution). | There is no context to redraw; it still prints its last frame rather than blank. |
| Only the printing window's charts change resolution; the registry is filtered by each view's `ownerDocument.defaultView`. | One bundle can serve charts in several windows; printing one must not re-lay out the others. |
| A redraw requested while a print frame is drawing (a density normalization step) is queued and run after it, at most four frames. | Nesting it inside the active GL pass would drop the chart's marks. |
| Width rows of a streamed (appended) trace whose CPU mirror is short are read back from the GPU and rescaled for the print. | Otherwise its outlines print at screen width. |

Print CSS (`@media print` in `XY_CHROME_CSS`) hides the modebar, tooltip,
tooltip cursor and crosshair, and asks the chart root not to split across
pages (`break-inside: avoid`). Charts print at their laid-out CSS size; a
fluid chart prints at the width it had on screen.

The Reflex adapter links the same ESM bundle (`xy/static/index.js`) and mounts
through `renderStandalone`, so it inherits the behavior with no adapter code.
`tests/test_print_browser.py` prints the shared-host, native-WebGL and
Reflex-client mount paths through CDP `Page.printToPDF` (which dispatches
`beforeprint`/`afterprint`) and reads the PDF back: the plot layer is embedded
at 4×, carries the series' pixels, and no inverted-alpha clear mask is present.
