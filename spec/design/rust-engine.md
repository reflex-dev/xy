# Rust Data Engine — Module Boundaries & FFI Protocol

**Status:** design. Decides what lives in Rust vs Python and how the FFI seam
evolves without rewrites. Grounded in the shipped engine: two-dependency
cdylib (`src/lib.rs`, ABI v49; `png` for static export, `argminmax` for M4's
SIMD argmin/argmax),
ctypes binding (`_native.py`), and
dispatch in `kernels.py`. The native core is required — `kernels.py` raises a
clear ImportError when it can't load, with no pure-Python fallback.

## 1. The placement rule

**Rust owns row-scan loops; Python owns decisions.** Precisely:

- If work is O(N) over data rows and sits on an interaction path (build,
  zoom, pan, drill) → Rust kernel.
- If work is O(traces), O(screen), or policy (tier choice, budget math, spec
  assembly, validation, warnings) → Python. Moving policy into Rust buys
  nothing (it's microseconds) and costs iteration speed — policy is what
  changes weekly.
- The client (JS) owns nothing O(N): it receives screen-bounded buffers only
  (§29). This boundary is what keeps the browser safe at 1B rows and it never
  moves.

### Current placement audit

| Concern | Today | Verdict |
|---|---|---|
| zone maps, encode_f32, m4, bin_2d, bin_2d_mean_color, min_max, histogram_uniform, normalize_f32, range/validity indices, polygon (lasso) selection, local_log_density | Rust (ABI v49) | correct — new equal-length x/y columns use a paired zone-map call with bit-identical per-column reductions; lasso ray casting (`xy_polygon_select`, §34) walks edges inside the point loop instead of one NumPy pass per edge, and buckets edges by y so a point tests only those spanning its row — the answer is the same crossing parity, without the per-edge full-length temporaries that made a 2048-vertex lasso cost ~370 ms over 160k candidates. Bucketing is declined below 16 vertices (the build outweighs the scans it saves) and for a non-finite polygon (slab bounds stop meaning anything); above 16 the slab count tracks the vertex count, capped at 256 and shed further so the CSR never exceeds 2²⁰ entries, which bounds both the allocation and its u32 cursors independently of what a caller passes; full-domain density first paint fuses binning with uniform or counted-u8 overlay sampling while retaining exact standalone outputs; mean-color binning (LOD doc §2) is an integer-only pipeline (checked-in sRGB⇄linear-u16 tables, alpha-weighted u64 sums) so grids are bitwise deterministic across thread counts and platforms; mesh/rectangle validity scans consume only columns not already proven finite by zone metadata |
| fixed-width string/bytes/bool factorization | Rust (ABI v36) | correct — compact palettes use a bounded L1-resident codebook with full-record collision checks and emit exact counts; U1 uses a direct Unicode-scalar table with endian support; ≥512k rows probe a prefix then encode disjoint chunks in parallel, merging late labels by canonical first-row order before any retry; Python sees only unique labels and retains display-label ordering policy |
| stable animation-key encoding for homogeneous fixed-width string/bytes/bool/integer/float columns | Rust (ABI v43) | correct — one borrowed row scan emits the two caller-owned u32 identity planes and reports the first duplicate pair; f16/f32 widen exactly to the f64 token contract and non-native arrays carry an explicit endian flag; Python validates shape/length, unwraps `to_numpy` columns and homogeneous object storage so a DataFrame key column routes at all, bounds padded temporaries for skewed string/bytes sequences, assembles exact public errors, and retains the reference encoder for mixed objects, trailing-NUL Python sequences, dates, and non-finite row diagnostics. Declined *data* (status 1) falls back; an out-of-contract *layout* (status 4) raises, so the two cannot be confused into a silent slow path |
| static display-list raster, row-banded polyline/point/segment paint, batched fill+stroke triangle meshes, affine scatter projection plus typed color/size resolution, density/heatmap colormap and sampling | Rust (ABI v36) | correct — commands borrow f32/u8 payload or canonical spans synchronously; compact stratified sampling reuses factorization counts; batched/banded output is byte-identical |
| signal processing: `xy_rfft`, `xy_welch_spectra`, `xy_spectrogram` | Rust (ABI v36) | correct — O(N) transforms over sample columns; Hann windowing and segment traversal are native, with Matplotlib-compatible `detrend_none` defaults; explicit pyplot detrending modes fail loudly until the kernel can select them deliberately |
| geometry/triangulation: `xy_delaunay_triangles`, `xy_polygon_triangles`, `xy_marching_squares`, `xy_marching_triangles`, `xy_streamlines`, `xy_vector_segments`, `xy_quad_mesh_triangles`, `xy_sector_triangles`, `xy_indexed_triangles`, `xy_triangle_edges` | Rust (ABI v36) | correct — output is screen-bounded index/vertex buffers; level choice and styling stay in Python |
| statistics: `xy_correlation`, `xy_weighted_ecdf`, `xy_histogram2d`, `xy_stacked_bounds` | Rust (ABI v36) | correct — row-scan reductions; binning policy and labels stay in Python. Unweighted `xy_histogram2d` fans out with per-worker u64 grids (integer merge, thread-count invariant); the weighted case stays serial because f64 accumulation order must not vary with core count (§21) |
| style/text helpers: `xy_css_check` (`css.rs`), `xy_svg_poly_path` (`svg.rs`) | Rust (ABI v36) | correct by a different rule — not O(rows) but O(points)/per-value on the export and validation paths, where per-item Python object churn dominates; error *messages* still assembled in Python |
| ohlc_decimate (when finance returns) | was NumPy-in-kernels.py | acceptable stopgap **only** because candles decimate to ≤px buckets; promote to Rust with the pyramid work |
| tier decisions, hysteresis, drill_seq, spec/emitters, channel resolution | Python | correct — keep |
| visible-count mask for drill | NumPy expression in `lod.visible_mask` | promote: it's O(N) per zoom step at 100M — fold into `xy_range_indices` (already exists) so count+indices come from one pass |

### Target Rust ownership (matches the priority list)

binning (1D/2D/channel-aware) ✅/plan · decimation (M4 ✅, OHLC plan) ·
range filtering (`xy_range_indices` ✅) · implicit uniform and compact-u8
stratified sampling (`xy_sample_range_indices` / `xy_stratified_sample_range_u8` ✅) · grouping/category encoding
(`xy_factorize_fixed` ✅ for contiguous fixed-width values; defensive Python
label canonicalization for mixed objects. Routing is decided by a bounded
4096-row probe on how *repetitive* the column is, never by how many categories
it holds: the native pass exists to keep N records out of Python, so it is
declined only for a near-unique id/key column, where Python must materialize
essentially the whole label set regardless. Wide records cross over sooner —
above 32 B they are declined once the probe is 95% distinct, at or below 32 B
only when it is entirely distinct) · histogram stats ✅ · quantiles (plan:
`xy_quantiles`, needed by box/violin) · box/violin stats (thin composition
over quantiles — stats in Rust, assembly in Python) · multi-resolution tile
generation (`tiles.rs` ✅, including stable-domain incremental updates) ·
Rust-owned streaming column buffers (plan: `stream.rs`, §5 below).

### Canonical snapshots and file-backed statistics

A writable in-memory coordinate array is copied at ingestion. Reusing its
unchanged values within the same figure can share the captured column,
including a scatter channel sourced from that coordinate array. Non-writable
arrays and memory maps can be borrowed. Keep their backing storage unchanged
while the chart uses it. Copy counts appear in the memory report. Rebuild or
append through chart APIs to publish new values.

A paired ingest compares each distinct shared writable source once, even
when only one coordinate is already present. Reused f64 inputs must have identical
bits, including signed zeros and NaN payloads. Only contiguous f64 channels
can share coordinate snapshots. A single zone answers bounds and counts
directly. An empty zone still reports NaN bounds. Plain aligned contiguous
one-dimensional NumPy float64 arrays skip dtype conversion and retain the
same ownership checks at ingestion.

XY owns the vectors it generates for error-bar endpoints and scalar area baselines. Those arrays
enter the store read-only without an additional snapshot. Supplied area
baselines retain the ordinary coordinate ownership rules.

For two new, distinct coordinates, ABI v48 adds
`xy_zone_maps_pair_snapshot`. Either output snapshot pointer may be null.
Each non-null pointer addresses a separate caller-owned f64 destination,
disjoint from both inputs and all other outputs. Each worker writes its own
consecutive range. Each value feeds the snapshot and the unchanged per-chunk
statistics in the same pass. The call returns the chunk count, or
`usize::MAX` on error, in which case all outputs must be discarded. The
original `xy_zone_maps_pair` symbol requests no snapshots and retains its
signature. The Python public kernel also retains its result shape.

The single and paired paths share one ordered scalar fold. Only finite
values contribute to the extrema and sums. Signed-zero ties retain the
platform's f64 min/max behavior. At the end of a chunk, the finite count
is the row count minus the null count. A positive maximum is the overall
maximum if it is positive, and negative infinity otherwise. The sums
still accumulate in original row order.

The paired loop supplies each source value to both operations. Each snapshot
still needs one allocation and one write per row. Unaligned f64 views and
non-contiguous inputs become aligned, contiguous arrays before the native
call, and that conversion counts as their copy. Never modify source buffers
while ingestion is running.

ABI v49 adds `xy_snapshot_bounds` for automatic continuous color and size
domains. It accepts a contiguous f64 input pointer, its length, a separate
f64 snapshot destination and two f64 bound destinations. The output always
preserves the input bits on success. Status 1 includes finite bounds,
0 means no finite values and -1 means all outputs must be discarded.
A channel with stable backing storage or a matching coordinate snapshot
uses the original domain scan. A conversion for alignment or stride already
owns its storage. An explicit domain needs no bounds scan.

On AVX2, each eight-value block loads two vectors and writes those original
values while calculating the finite bounds. A plain scalar copy loop
compiled into a separate memcpy followed by a scan on x86-64. Remaining
elements use the existing ordered reduction. Signed-zero ties across lanes
take the first zero, as in the existing AVX2 scan. The same row partition
is used with and without snapshots. Other CPUs and `XY_SIMD=0` use the
scalar path. No bounded or missing value is substituted in the captured
data.

Only full read-only mappings opened by the XY f64 loader or builder use a
persistent sidecar. The loader records the file identity and timestamps from
the opened descriptor. Cache version 2 checks these alongside size, row
count and chunk size. A slice, offset, unverified external mapping or private
copy-on-write view computes statistics directly from its own bytes. Cache
misses and unavailable filesystems leave the actual data usable. Only arrays
with a live mapping in their backing chain count toward mapped bytes. A
writable copy of a mapping stored in RAM gets an ordinary snapshot.

Masked numeric values and missing durations are missing samples. Bar and
column marks omit rows with a missing position or value in the affected
series. Histograms exclude those samples from both the automatic range and
the counts. A masked numeric column uses one owned float64 array with the
mask applied in place. A masked timestamp uses its own unit’s NaT before
conversion to epoch milliseconds. Continuous color and size channels omit
masked samples from inferred bounds and return null for those values in
exact picks. Finite durations retain their input unit.
Timezone-bearing timestamps use the UTC instant in epoch milliseconds.
For object arrays, preserve the absolute instant of each timestamp even
when local times repeat during daylight saving transitions. Convert to
whole milliseconds by rounding down, including before 1970. Python dates
and naive datetimes keep their wall time at UTC. Missing entries (None,
NaN, pandas NA and NaT) remain missing, and an all-NaT column keeps its
time axis. Typed datetime arrays retain the vectorized conversion path.
Date positions on bar and column plots use the same units as lines,
including horizontal orientation.

## 2. Module boundaries (crate layout)

```
src/                                          # 15,423 lines shipped, 8 modules
  lib.rs        (3073)  # C ABI shell ONLY: extern fns, pointer/len marshaling,
                        #   ABI_VERSION, the ffi_guard panic shield (§3.2 E4),
                        #   and the mutex-guarded handle registry backing
                        #   tiles.rs. No math. Every fn: null/len checks →
                        #   slice → call kernels::*/raster::* → write out-params.
  kernels.rs    (6113)  # pure safe Rust row-scan kernels: zone maps/encode/M4,
                        #   binning + sampling, factorization, histogram/min-max/
                        #   normalize/range+validity indices, density, signal
                        #   (rfft/Welch/spectrogram), geometry (Delaunay, marching
                        #   squares/triangles, streamlines, vector segments),
                        #   correlation/weighted ECDF/stacked bounds.
                        #   No unsafe, no I/O.
  raster.rs     (3423)  # the entire native rasterizer — the whole static PNG
                        #   export path below Python's geometry/scale/colormap
                        #   computation. Consumes a tagged display-list command
                        #   stream (optionally borrowing f32/u8 payload or
                        #   canonical spans) and paints into a straight-alpha
                        #   RGBA8 framebuffer the caller owns:
                        #     · scanline polygon fill, flat + linear gradient,
                        #       with a rectangle fast path
                        #     · SDF/distance-based stroke and point-symbol paint
                        #       (round caps/joins and AA fall out of the metric)
                        #     · affine scatter projection, typed per-point color/
                        #       size resolution, batched triangle meshes, segments
                        #     · image blit incl. density/heatmap colormap sampling
                        #     · text, blitted and bilinearly scaled from font.rs
                        #     · row-banded multithreaded paint (std::thread::scope,
                        #       byte-identical to the serial path) and the fused
                        #       raster→PNG encode via `png`/fdeflate.
                        #   No unsafe; owns the `png` dependency.
  font.rs       (2503)  # generated by scripts/gen_font.py — do not hand-edit.
                        #   Baked DejaVu Sans grayscale coverage atlas for
                        #   raster.rs: 424 glyph records (advance, w, h, left,
                        #   top, coverage offset/len) at BASE_PX=16 plus the
                        #   row-major coverage bytes, and EXTRA_CODEPOINTS, the
                        #   sorted table of the 329 non-ASCII codepoints. Data
                        #   only — no shaping, no FreeType, no unsafe. Coverage
                        #   limits are a product constraint, not a detail: §2.1.
  css.rs         (788)  # tiered CSS value/color validation behind `xy_css_check`.
  svg.rs          (58)  # screen-space coordinate serialization for the SVG path:
                        #   `poly_path` alone, folding parallel f64 x/y arrays
                        #   into one `M`/`L` path-data string with Python-matching
                        #   2-decimal fixed-point trimming (including the `-0`
                        #   case). Rejects length-mismatched, empty, or non-finite
                        #   input by returning None. Deliberately narrow: it
                        #   exists to kill one Python string per point, and the
                        #   rest of SVG scene construction stays in Python.
  simd.rs        (448)  # AVX2 twins of eligible kernels, runtime-dispatched (§3.4),
                        #   and `try_argminmax` (the `argminmax` crate, for M4).
                        #   The one module besides lib.rs allowed `unsafe`.
  tiles.rs      (1050)  # pyramid build/compose/incremental append, plus the
                        #   mean-color planes for channel-bearing traces
                        #   (build_color/compose_color, LOD doc §2/§4.1; colored
                        #   pyramids refuse appends and rebuild lazily). Owns tile
                        #   memory; handles are opaque u64 ids over the ABI (§3.3).
  stream.rs             # (plan) Rust-owned canonical append buffers.
  stats.rs              # (plan) quantiles/box/violin/factorize.
```

Line counts are `wc -l` at this revision and drift with the code; the ordering
(kernels > raster > lib > font > css > tiles > simd > svg) is the stable fact —
rasterization is the second-largest thing in the crate, and it is not a helper.

Rules: `lib.rs` is the only file with `unsafe` (except `simd.rs`, §3.4 rule
3); kernel modules are pure
functions over slices (fuzzable, testable without FFI); **dependencies are
minimized, not prohibited** (policy 2026-07-05): a crate may be added when it
pays for itself — measured win, small dependency tree, well-maintained — and
the C-ABI/one-cdylib-per-platform property is preserved. Note the dev sandbox
cannot reach crates.io, so required crates must be vendored or the sandbox
loses local build/test; prefer feature-gated optional deps (e.g. SIMD
argminmax, tsdownsample-class speed) with the lean build as default.
`argminmax` (M4, §3.4) is a plain dependency, not a gated one: the release
wheels build xy-core with its default Cargo features (`hatch_build.py` runs a
plain `cargo build --release`), so a gated crate would not reach users. It is
used with `default-features = false, features = ["float"]`; its tree is
`argminmax` + `num-traits` (+ `autocfg` at build).

Release profile (`Cargo.toml`, 2026-07-27): `lto = "fat"`, `codegen-units =
1`, `strip = true`. Fat LTO measured no runtime change over thin on the §12
native scatter bench (run-to-run noise ±15% dominates) but cuts the cdylib
~15% (1.51 → 1.29 MB); strip removes `.symtab`/debuginfo only — `.dynsym`,
which ctypes binds against, survives. `panic` must stay `unwind`: the C-ABI
backstop in `lib.rs` converts kernel panics into sentinel returns via
`catch_unwind`, and `panic = "abort"` would turn them into aborts of the
embedding CPython process (the wasm target alone builds with
`-C panic=abort` in `build_release_artifacts.yml`, where unwinding is
unsupported anyway).
PGO is a known open lever, not adopted: it needs a per-target training
workload and profdata plumbing in the release matrix; revisit when a
benchmark shows a branch-bound kernel on the hot path.

### 2.1 Native text is a bounded subset, and misses are visible

Declining FreeType bought the single-cdylib property (§3.1) and paid for it in
Unicode coverage. `font.rs` bakes exactly 424 glyphs: ASCII 32–126 (95) plus
the 329 codepoints enumerated in `font::EXTRA_CODEPOINTS` — the Latin-1
Supplement and Latin Extended-A letters (U+00C0–U+017F, which carry Western,
Central, and Northern European orthographies), non-ASCII currency symbols,
lowercase Greek (α–ω) and the eleven uppercase Greek letters that differ from
Latin forms (Γ Δ Θ Λ Ξ Π Σ Υ Φ Ψ Ω), math operators
(`∂ ∇ ∈ − ∓ √ ∝ ∞ ∫ ≈ ≠ ≤ ≥`), the left and right arrows only, super/subscript
digits and a handful of subscript letters, typographic quotes, en/em dashes,
and a few symbols (`° ± × · µ ²³¹ …`).

Still absent: Cyrillic, CJK, Arabic, emoji, and the Latin blocks beyond
Extended-A — so Vietnamese (Latin Extended Additional) and Romanian's `ș`/`ț`
(Latin Extended-B) are **not** covered. Coverage is a bounded set of blocks,
not a language guarantee.

The failure mode used to be worse than the coverage gap. `glyph_index` returned
`None` for an uncovered codepoint and the paint loop's `let … else { continue; }`
dropped that character **before** the advance was applied — the glyph was
deleted, not substituted, and the following glyphs closed up over the hole. No
tofu box, no fallback, no warning. `"Müller"` rasterized as `"Mller"`; a fully
non-Latin label rasterized as nothing. The anchoring pass summed advances
through the same filter, so a centered label was positioned on its *shortened*
width — the loss was self-consistent and therefore invisible.

That violated §28 (no silent decisions). `glyph_index` (`src/raster.rs`) now
substitutes **U+FFFD** for any codepoint the atlas lacks, so the miss occupies
space and is visible in the output; the anchoring pass sums the replacement
glyph's real advance, so the label's width is honest. Two exceptions stay
invisible on purpose: control and zero-width characters (U+200B–U+200F, U+FEFF)
have nothing to show, and **whitespace maps to the ASCII space glyph** rather
than to a box — locale-aware number formatting emits NBSP (U+00A0) and narrow
NBSP (U+202F) as group separators, and those reach the rasterizer through
ordinary tick labels, where a box would be plainly wrong.

A warning surfaced at the Python export boundary (where messages belong, §4)
remains the complete fix and is not yet implemented. The documented escape for
real coverage is `engine=xy.Engine.chromium`, and the user-facing statement of
the same limitation lives in `spec/api/styling.md` §"Native text coverage" —
these two must be amended together. The bound applies to the native raster
formats only; the SVG and PDF export paths have their own text contracts.

## 3. FFI protocol — how it evolves without rewrites

### 3.1 What's already right (keep as law)

- **C ABI + ctypes, no PyO3**: no per-CPython builds; consumers install the
  compiled wheel without a Rust or crate-registry dependency.
- **Caller-allocated buffers**: Python (NumPy) allocates outputs; Rust writes
  into them and returns counts. No cross-language ownership for array data.
- **f64 in, f32 out** for geometry (offset-encoded, §16); u32 for indices.
- **Lockstep `ABI_VERSION`** in `src/lib.rs` + `_native.py`, checked at load,
  hard error on mismatch — an old wheel never mis-calls a new lib.
- **The native core is the single implementation.** There is no pure-Python
  fallback; every kernel is tested directly against the Rust core, and a
  platform that can't load the core gets a clear ImportError, not a degrade.

### 3.2 Evolution rules (the anti-rewrite discipline)

- **E1 — additive by default**: new capability = new `xy_*` symbol. Existing
  signatures are immutable once shipped in a release; changing one means a
  new name (`xy_bin_2d_v2`) + ABI bump, old symbol kept for one minor cycle.
- **E2 — flags-struct for growth-prone kernels**: kernels we *know* will grow
  options (tile fetch, channel binning) take a final `*const FcOpts` pointer
  to a versioned plain-C struct (`{u32 size; ...}`); size-checked so old
  callers pass smaller structs safely. This is how we avoid v2/v3 name churn
  for the pyramid API specifically.
- **E3 — no callbacks across the ABI**: Rust never calls back into Python.
  Progress/streaming = polling functions. Keeps the seam re-entrant and GIL-
  trivial (all kernels release the GIL implicitly since ctypes calls do).
- **E4 — errors are return codes, never panics across FFI.** The panic shield
  has landed: `lib.rs` defines `ffi_guard(sentinel, body)` —
  `catch_unwind(AssertUnwindSafe(body)).unwrap_or(sentinel)` — and wraps every
  entry point that does work in it, directly or through another guarded entry
  point (such as `xy_zone_maps_pair_snapshot` for `xy_zone_maps_pair`),
  so any panic becomes that entry point's error sentinel instead of unwinding
  across `extern "C"`. Output buffers may be partially written on that path,
  exactly like the existing invalid-argument paths. Still outstanding:
  sentinels are per-kernel ad hoc
  (`0`, `usize::MAX`, `-1`/`-2`) rather than one documented negative error
  enum; unifying them is a work item for the next ABI bump.
- **E5 — threading stays inside**: parallel kernels use `std::thread::scope`
  inside the call; the ABI stays synchronous. Fan-out gates are per cost
  class, with named constants in `kernels.rs` recording the measured
  crossover rationale: compute-bound scans (M4, uniform histogram,
  ~2.5–3 ns/row) cross at 128k rows; general scans (min/max, sortedness,
  range/validity, f32 encode/normalize) keep the 512k gate. Where each worker
  owns a private accumulator the row gate is only a floor: `bin_2d` caps
  workers at points per cell and `histogram_uniform` at points per bin, so an
  accumulator as large as the input stays serial. M4 caps workers at its
  bucket count because splits fall only on bucket edges; it finds those edges
  by binary search so clustered x values do not add repeated linear scans.
  Zone maps cross earlier, at two complete 65,536-row chunks, because chunks
  are independent and require no merge; worker count is also capped by actual
  chunks. All gates scale to at most 18 workers. CodSpeed stays serial because
  its simulator sums thread instructions rather than wall time.
  Incremental build = handle + `xy_pyramid_append`, which mutates a live
  pyramid in place under the registry lock. A polling entry point
  (`xy_pyramid_poll`) for genuinely async builds is not built; if one is ever
  needed it follows E3 (poll, never call back).

### 3.3 Opaque handles (for tiles/streams)

Arrays-in/arrays-out stops working when Rust must own long-lived state
(pyramid, append buffers). Pattern:

```c
/* build: nonzero handle, or 0 on invalid arguments */
uint64_t xy_pyramid_build(const double* x, const double* y, size_t len,
                          double x0, double x1, double y0, double y1,
                          uint32_t base_dim);
/* build with mean-color planes (LOD doc §2). The color source is exactly
   one of idx (per-point LUT index, with lut as 1..=256 RGBA8 rows) or
   rgba (per-point straight-alpha RGBA8); the other pointer is NULL */
uint64_t xy_pyramid_build_color(const double* x, const double* y, size_t len,
                                const uint8_t* idx, const uint8_t* rgba,
                                const uint8_t* lut, size_t lut_len,
                                double x0, double x1, double y0, double y1,
                                uint32_t base_dim);
/* append: 1 applied; 0 on stale/busy handle, bad args, a point outside
   the pyramid's original domain, or a colored pyramid (its colors are
   unknown to this entry point — caller invalidates and rebuilds lazily).
   Never partially mutates. */
int32_t xy_pyramid_append(uint64_t handle, const double* x,
                          const double* y, size_t len);
/* count over a window: 1 ok, 0 on stale handle/bad args */
int32_t xy_pyramid_count(uint64_t handle, double lo_x, double hi_x,
                         double lo_y, double hi_y, double* out_count);
/* compose window into a w×h grid: level used (>=0), -1 stale/bad args,
   -2 window outresolves the pyramid past max_upsample (caller re-bins
   exactly and discloses) */
int32_t xy_pyramid_compose(uint64_t handle, double lo_x, double hi_x,
                           double lo_y, double hi_y, size_t w, size_t h,
                           size_t max_upsample, float* out);
/* compose plus the mean-color plane: counts bit-identical to
   xy_pyramid_compose; -2 also for a pyramid built without color planes */
int32_t xy_pyramid_compose_color(uint64_t handle, double lo_x, double hi_x,
                                 double lo_y, double hi_y, size_t w, size_t h,
                                 size_t max_upsample,
                                 float* out, uint8_t* out_rgba);
/* free: 1 if it existed, 0 for stale/unknown */
int32_t xy_pyramid_free(uint64_t handle);
```

Note this API took explicit bounds plus `base_dim` rather than the E2
flags-struct; the option set stayed small enough that a versioned `FcOpts`
would have been ceremony. E2 still governs the channel-binning kernels.

Handles are indices into a Rust-side registry (mutex-guarded slab), not raw
pointers — a stale/double-freed handle is an error code, not UB. Python wraps
each in an object with `__del__`/weakref finalizer.

### 3.4 SIMD (contained in `src/simd.rs`)

The cdylib builds for baseline x86-64 (SSE2), so hot scans never see 256-bit
registers unless we ask. `simd.rs` holds branch-free clones of selected
kernels compiled under `#[target_feature(enable = "avx2")]` (LLVM
autovectorizes them — no hand-written intrinsics unless a loop demonstrably
fails to vectorize) with runtime `is_x86_feature_detected!` dispatch and a
`XY_SIMD=0` kill switch. It also wraps the `argminmax` crate
(`try_argminmax`), which dispatches at run time on its own (SSE4.1/AVX2/
AVX-512 on x86, NEON on aarch64); the kill switch covers it too.

Rules, in priority order:

1. **Bitwise parity is non-negotiable.** Only order-independent kernels are
   eligible: integer counts, exact comparisons, truncation casts, min/max.
   Float *accumulation* (zone-map sum/sum_sq) must stay scalar — vector
   reassociation changes the result. Parity is enforced by fuzz tests in
   `simd.rs` comparing SIMD vs scalar on hostile data.
2. **Only measured wins ship.** Every dispatch is justified by a before/after
   number (via the kill switch); a kernel where the two-phase restructure
   loses (histogram's scatter-dominated loop) is documented at its scalar
   definition and NOT dispatched. It lost on M4's per-row bucket state machine
   too, so M4 windows that average at least 8 rows per bucket
   (`M4_BUCKET_WALK_MIN_ROWS`) walk whole buckets instead and hand the y of
   each bucket of 32+ rows to `try_argminmax` (3–9× at 1M points, single
   thread); shorter buckets take a scalar scan. Sparser
   windows (deep zooms) keep the per-row loop, which is faster there. A fuzz
   test in `kernels.rs` checks that both M4 paths emit the same rows.
3. **`unsafe` containment.** This module is the one exception to "unsafe only
   in `lib.rs`": the `#[target_feature]` wrappers are unsafe to call, and
   every call site sits behind a safe `try_*` fn that checks detection first.
   Kernels code never writes `unsafe` — it calls `simd::try_*` and falls back.
4. **aarch64 needs no twin.** NEON is part of the aarch64 baseline, so the
   scalar kernels already autovectorize at full width there (argminmax picks
   NEON itself).

## 4. What Python keeps forever

Ingest normalization (pandas/arrow/dtype coercion — ecosystem glue),
`ColumnStore`/zone-map bookkeeping (thin, O(chunks)), all spec emission,
tier/budget policy, channel *resolution* (mode inference, palette, warnings),
validation and error messages (the new bounds/bool hardening lives at this
layer and belongs there), widget/comm transport. This layer is the product's
personality; keeping it in Python is a feature.

## 5. Streaming append (Phase-0 landed Python-side; Rust `stream.rs` later)

**Landed (Phase-0, Python-side canonical):** `Column.append` grows an
amortized capacity buffer and extends zone maps incrementally (only chunks
at/after the old length recompute — the splice is bitwise identical to a
from-scratch ingest). `Figure.append(trace_id, x, y, color=, size=)`
validates atomically (line appends must continue the sorted series;
categorical channels and shared columns are rejected for now), frees the
trace's pyramid for lazy rebuild, exits any drill, and returns an `append`
message carrying a complete fresh payload in the split layout — screen-bounded
by construction (§29), so the wire never needs deltas, and shipped exactly
once per tick (wire-protocol §4: the widget host rides the spec/buffers trait
update; the socket host pushes a `msg`). Encode offsets stay sticky across
appends (`Column.suggest_offset` retains the last shipped offset while every
value remains within one span of it), making consecutive payloads retain
byte-identical prefixes. The client updates only the traces named in
`affected`: a direct scatter/line with unchanged encoding extends existing
GPU buffers with tail-only `bufferSubData` uploads into capacity-doubling data
stores; anything else rebuilds. It applies the follow policy (refit when at
home, slide when pinned to the live right edge, hold when inspecting history),
then refines tiered traces through the normal stale-while-revalidate path
(§17), coalesced to at most one round-trip per 300 ms burst; at home,
re-decimation is skipped when recorded `decimation_px` covers the plot.

**Still future (`stream.rs`):** Rust-owned chunked append buffers with
zone maps computed on seal, and — the important one — appends marking
intersecting pyramid tiles dirty with lazy per-tile rebuild (bounded: a
stream touching one region rebuilds ~1 tile/level). Phase-0 instead frees
the whole pyramid on append, so a >2M-point stream pays a full pyramid
rebuild on its next far-out view — recorded, not hidden. ABI:
`xy_stream_new/append/seal/free` + the pyramid fetch reading through the
stream handle.

## 6. Implementation order

E4's panic shield and the `tiles.rs` pyramid handles (LOD phases 3-4) have
landed; the remainder, in order:

1. E4 error enum — unify the ad-hoc per-kernel sentinels into one documented
   negative enum (with the next ABI bump, cheap insurance).
2. `xy_bin_2d_channels` (LOD doc phase 1) — first FcOpts-style kernel.
3. Fold drill visible-count into `xy_range_indices` (one pass, count+idx).
4. `stats.rs`: `xy_quantiles` (+ box/violin composition) — unblocks rank-8
   box plots with Rust-grade interaction.
5. `stream.rs` append (after Arrow ingest lands).
