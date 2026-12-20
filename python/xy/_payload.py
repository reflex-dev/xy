"""Wire-spec compiler for `Figure`: `build_payload` plus the per-kind
emitters and the Tier-2 density/sample specs, and the `_PayloadWriter` that
owns the binary blob + column table. Split out of `_figure.py` as a mixin;
`Figure` inherits `PayloadMixin`, so every `self.*` resolves through the
concrete `Figure` via the MRO (§29: data moves as typed binary buffers)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Optional

import numpy as np

from . import _dodge, _linkgeom, _native, _validate, channels, interaction, kernels, lod
from ._trace import Trace
from .columns import Column
from .config import (
    DECIMATION_THRESHOLD,
    DENSITY_GRID,
    DENSITY_SAMPLE_SEED,
    DENSITY_SAMPLE_TARGET,
    MAX_ANIMATION_MATCH_ROWS,
    PROTOCOL_VERSION,
)

if TYPE_CHECKING:
    # Type-only host base so the mixin's `self.*` resolves against the Figure
    # surface (a Protocol, so no inheritance cycle); runtime base is `object`.
    from ._hosts import FigureHost as _Host
else:
    _Host = object

# Per-row index kernels (range_indices, bin_2d_indices, the sample-range
# family) return u32 row ids. Traces with more rows than this ship the density
# grid alone (bin_2d counts in size_t and stays exact) and drop the u32-limited
# point-sample overlay / drill paths — recorded per update, never silent (§28).
_U32_MAX = (1 << 32) - 1


_EMITTED_DTYPES = {
    "u8": np.dtype(np.uint8),
    "u32": np.dtype("<u4"),
    "f64": np.dtype("<f8"),
    "f32": np.dtype("<f4"),
}


def _emitted_column_dtype(meta: dict[str, Any]) -> np.dtype[Any]:
    """NumPy dtype named by one emitted column's wire metadata."""
    return _EMITTED_DTYPES.get(str(meta.get("dtype", "f32")), _EMITTED_DTYPES["f32"])


def _decode_emitted_values(
    values: np.ndarray,
    meta: dict[str, Any],
    budget: Optional[int] = None,
) -> np.ndarray:
    """Sample emitted rows, then undo their wire offset/scale encoding.

    ``values`` may be a scalar column or a two-dimensional row table. Sampling
    always selects axis-0 rows, so multi-component channels such as RGBA stay
    aligned with the geometry sample that consumes them.
    """
    if budget is not None and len(values) > budget:
        selected = np.linspace(0, len(values) - 1, budget, dtype=np.intp)
        values = values[selected]
    decoded = np.asarray(values, dtype=np.float64)
    if "offset" in meta or "scale" in meta:
        decoded = decoded / float(meta.get("scale", 1.0) or 1.0) + float(meta.get("offset", 0.0))
    return decoded


class _PayloadWriter:
    """Accumulates the binary blob + column table for `build_payload`.

    The single place that knows the wire encoding, so every chart type ships
    columns the same way (§29): `ship` for offset-encoded geometry (§4), and
    `ship_scalar` for raw f32 channels/grids already in final units, and
    `ship_u8` for byte-precision categorical/density values. Adding a chart
    means calling these, not re-implementing the encoding.
    """

    def __init__(
        self,
        *,
        split: bool = False,
        borrow_heatmaps: bool = False,
        point_overlay: bool = True,
    ) -> None:
        # split=True: every column ships as its own wire buffer — spec entries
        # carry `buf` (the wire-buffer index) with byte_offset 0, and
        # `buffers()` returns per-column views with no join copy. Packed mode
        # keeps the single `blob()` with global byte offsets (standalone
        # export, streaming-refresh reopen state).
        self.columns: list[dict[str, Any]] = []
        self._chunks: list[bytes | np.ndarray] = []
        # One retained encoded array per column, aligned with ``columns``.
        # Legend placement reads this bounded *emitted* geometry before blob
        # assembly, so an M4-preserved spike cannot be missed by a second,
        # unrelated sample of the canonical source.
        self._column_arrays: list[np.ndarray] = []
        self._pos = 0
        self._split = split
        self.borrow_heatmaps = borrow_heatmaps
        self.borrowed: list[np.ndarray] = []
        # point_overlay=False: skip the density tier's sampled point overlay.
        # Only the *raster* exporters set this. They draw density traces
        # through `_emit_grid`, which never reads `density["sample"]`, so on
        # that path the overlay is an O(N) SplitMix scan plus two gathers whose
        # result no pixel consumes. The browser client *does* draw it
        # (`50_chartview.ts`), so `build_payload`/`build_payload_split` must
        # keep shipping it.
        self.point_overlay = point_overlay

    def ship(self, values: np.ndarray, col: "Column", *, scale: str | None = None) -> int:
        """Offset-encoded geometry column: `(v - offset) * scale` as f32
        (§4/§16). Scale is 1.0 except for absurd-magnitude domains, where it
        normalizes so finite f64 can't overflow to ±inf in f32 (§19).
        `scale` is the target axis scale: log-family axes pin the offset to
        0.0 (`lod.geometry_offset`) so relative f32 precision survives the
        shader-side transform."""
        # Direct append payloads need a stable encoding so their previous
        # bytes remain a prefix of the new column. Log-family axes retain
        # their required zero origin; linear axes use the column's sticky
        # shipped offset and re-center only when it leaves the safe span.
        offset = (
            lod.geometry_offset(scale, col.min, col.max)
            if lod.pins_offset_to_zero(scale)
            else col.suggest_offset()
        )
        encoded = lod.encode_f32_values(
            values,
            offset,
            col.min,
            col.max,
            kind=col.kind,
        )
        return self._append(encoded.values, encoded.meta)

    def ship_scalar(self, values: np.ndarray) -> int:
        """Raw f32 column already in final units (no offset): channel/grid/heights."""
        enc = np.ascontiguousarray(values, dtype=np.float32)
        return self._append(enc, {})

    def ship_u8(self, values: np.ndarray) -> int:
        """Raw byte column, padded so every later f32 column stays aligned."""
        enc = np.ascontiguousarray(values, dtype=np.uint8).reshape(-1)
        index = len(self.columns)
        if self._split:
            # One buffer per column: fold the alignment padding into the u8
            # buffer itself (spec `len` still counts only real values), so the
            # split layout stays a byte-identical repack of the packed blob.
            padding = (-len(enc)) % 4
            padded = np.concatenate([enc, np.zeros(padding, np.uint8)]) if padding else enc
            self.columns.append(
                {"buf": len(self._chunks), "byte_offset": 0, "len": int(len(enc)), "dtype": "u8"}
            )
            self._column_arrays.append(enc)
            self._chunks.append(padded)
            self._pos += padded.nbytes
            return index
        self.columns.append({"byte_offset": self._pos, "len": int(len(enc)), "dtype": "u8"})
        self._column_arrays.append(enc)
        self._chunks.append(enc)
        self._pos += enc.nbytes
        padding = (-self._pos) % 4
        if padding:
            self._chunks.append(bytes(padding))
            self._pos += padding
        return index

    def ship_u32(self, values: np.ndarray) -> int:
        """Raw uint32 identity words used by keyed transitions.

        Keys remain binary row data, never JSON metadata. Packed and split
        layouts share the ordinary four-byte alignment contract.
        """
        enc = np.ascontiguousarray(values, dtype="<u4").reshape(-1)
        return self._append(enc, {"dtype": "u32"})

    def borrow_f64(self, values: np.ndarray) -> int:
        """Register canonical f64 storage as a synchronous raster-only span.

        Span 0 is the owned payload blob; borrowed arrays start at 1. Nothing
        about the public browser payload uses this representation.
        """
        arr = np.ascontiguousarray(values, dtype="<f8").reshape(-1)
        span = len(self.borrowed) + 1
        self.borrowed.append(arr)
        index = len(self.columns)
        self.columns.append({"span": span, "byte_offset": 0, "len": int(len(arr)), "dtype": "f64"})
        self._column_arrays.append(arr)
        return index

    def ship_values(
        self, values: np.ndarray, *, kind: str = "float", scale: str | None = None
    ) -> int:
        """Offset-encoded temporary geometry not backed by a canonical Column."""
        vals = np.ascontiguousarray(values, dtype=np.float64)
        bounds = kernels.min_max(vals)
        lo, hi = bounds if bounds is not None else (0.0, 0.0)
        offset = lod.geometry_offset(scale, lo, hi) if bounds is not None else 0.0
        encoded = lod.encode_f32_values(vals, offset, lo, hi, kind=kind)
        return self._append(encoded.values, encoded.meta)

    def _append(self, enc: np.ndarray, meta: dict[str, Any]) -> int:
        # Retain the encoded array until blob assembly so each column is copied
        # once into the final bytes object, rather than once in `tobytes()` and
        # again by `join` — and split mode ships these views with no copy at all.
        enc = np.ascontiguousarray(enc)
        idx = len(self.columns)
        if self._split:
            # `buf` indexes the wire buffer list (== `_chunks`), which can
            # drift from the column table (`borrow_f64` columns own no chunk).
            self.columns.append(
                {"buf": len(self._chunks), "byte_offset": 0, "len": int(len(enc)), **meta}
            )
        else:
            self.columns.append({"byte_offset": self._pos, "len": int(len(enc)), **meta})
        self._column_arrays.append(enc)
        self._chunks.append(enc)
        self._pos += enc.nbytes
        return idx

    def decoded_column(self, index: int, budget: Optional[int] = None) -> np.ndarray:
        """Decode one already-emitted column, optionally with a bounded sample."""
        values = self._column_arrays[int(index)].reshape(-1)
        meta = self.columns[int(index)]
        return _decode_emitted_values(values, meta, budget)

    def decoded_column_rows(
        self,
        index: int,
        components: int,
        budget: Optional[int] = None,
    ) -> np.ndarray:
        """Decode a bounded row sample from a multi-component emitted column."""
        if components <= 0:
            raise ValueError("column components must be positive")
        values = self._column_arrays[int(index)].reshape(-1, components)
        meta = self.columns[int(index)]
        return _decode_emitted_values(values, meta, budget)

    def blob(self) -> bytes:
        return b"".join(
            chunk if isinstance(chunk, bytes) else chunk.data.cast("B") for chunk in self._chunks
        )

    def buffers(self) -> list[memoryview]:
        """Per-column wire buffers (split mode): zero-copy views over the
        encoded chunks, ready to ship as separate binary comm frames."""
        return [
            memoryview(c).cast("B") if isinstance(c, bytes) else c.data.cast("B")
            for c in self._chunks
        ]


class PayloadMixin(_Host):
    def build_payload(self, px_width: Optional[int] = None) -> tuple[dict[str, Any], bytes]:
        """Encode every trace for first paint: (spec, binary buffer blob).

        Per-kind logic lives in `_emit_<kind>` methods dispatched here — adding a
        chart type means adding one emitter, not editing this loop. Direct traces
        ship whole columns offset-encoded (§4); long lines ship M4-decimated
        (§5 Tier 1); dense scatter ships a density grid (§5 Tier 2). Every
        reduction is recorded in the spec — no silent quality changes (§28).
        """
        pw = _PayloadWriter()
        spec = self._payload_spec(pw, self._resolve_px_width(px_width))
        return spec, pw.blob()

    def build_payload_split(
        self, px_width: Optional[int] = None
    ) -> tuple[dict[str, Any], list[memoryview]]:
        """`build_payload` with per-column wire buffers instead of one blob.

        Same emitters, same encoded bytes — but the columns ship as a list of
        borrowed buffer views, skipping the join copy (the single largest
        allocation of a direct-tier build). The spec says so explicitly:
        `buffer_layout: "split"`, and each column entry carries `buf`, its
        index into the buffer list (§29 — the comm protocol already carries
        multi-buffer messages on the update path; this extends it to first
        paint).
        """
        pw = _PayloadWriter(split=True)
        spec = self._payload_spec(pw, self._resolve_px_width(px_width))
        spec["buffer_layout"] = "split"
        return spec, pw.buffers()

    def _build_raster_payload(
        self, px_width: Optional[int] = None
    ) -> tuple[dict[str, Any], bytes, tuple[np.ndarray, ...]]:
        """Private static-export payload with borrowed canonical heatmap spans."""
        pw = _PayloadWriter(borrow_heatmaps=True, point_overlay=False)
        spec = self._payload_spec(pw, self._resolve_px_width(px_width))
        return spec, pw.blob(), tuple(pw.borrowed)

    def _resolve_px_width(self, px_width: Optional[int]) -> int:
        if px_width is None:
            # A concrete chart should pay for the pixels it can display, not
            # the historical 2048px fluid-layout fallback. Responsive charts
            # keep that headroom until the browser reports a real width; live
            # resize/view requests then refine the decimation for the new size.
            width = self.width
            px_width = (
                int(width)
                if isinstance(width, (int, float)) and not isinstance(width, bool)
                else 2048
            )
        px_width, _ = lod.screen_shape(px_width, 16)
        return px_width

    def _payload_spec(self, pw: "_PayloadWriter", px_width: int) -> dict[str, Any]:
        # Fresh per build: dodge offsets depend on ranges and sizes that may
        # change between builds, but never during one.
        self._dodge_build_cache: Optional[dict[int, np.ndarray]] = {}
        # `_range` is an O(traces x chunks) autorange scan and is invariant
        # while this build runs (emitters only touch shipped_sel/drill state),
        # so each axis pays for it once even when many traces share an axis.
        ranges: dict[str, tuple[float, float]] = {}

        def axis_range(axis_id: str) -> tuple[float, float]:
            r = ranges.get(axis_id)
            if r is None:
                ranges[axis_id] = r = self._range(axis_id)
            return r

        self._validate_coords()
        self._validate_funnel_axes()
        spec_traces = []
        for t in self.traces:
            xr = axis_range(t.x_axis)
            yr = axis_range(t.y_axis)
            spec_traces.append(
                self._emit_trace(t, pw, (min(xr), max(xr)), (min(yr), max(yr)), px_width)
            )
        axis_specs = {
            axis_id: self._axis_spec(axis_id, axis_range(axis_id)) for axis_id in self.axis_options
        }

        spec = {
            "protocol": PROTOCOL_VERSION,
            "width": self.width,
            "height": self.height,
            "title": self._optional_text(self.title, "title"),
            "x_axis": axis_specs["x"],
            "y_axis": axis_specs["y"],
            "axes": axis_specs,
            "traces": spec_traces,
            "columns": pw.columns,
            "backend": kernels.BACKEND,
            "show_legend": self.show_legend,
            "view": {
                "ranges": {axis_id: list(axis["range"]) for axis_id, axis in axis_specs.items()}
            },
        }
        if self.title_options:
            spec["title_options"] = [
                {
                    **{key: value for key, value in entry.items() if key not in {"y", "pad"}},
                    "geometry": pw.ship_scalar(
                        np.asarray(
                            (entry.get("y", 1.0), entry.get("pad", 8.0)),
                            dtype=np.float64,
                        )
                    ),
                }
                for entry in self.title_options
            ]
        if self.coords != "cartesian":
            spec["coords"] = self.coords
        if self.palette is not None:
            # Chart-level categorical cycle (`xy.theme(palette=...)`). Every
            # trace already bakes its own color and every categorical channel
            # ships its own resolved `palette`, so this is only the indexed
            # fallback the STATIC exporters use for a trace that carries no
            # style color. The browser client never reads it — it works from
            # `trace.color.palette` — which is why omitting it (no chart
            # palette set) leaves existing specs byte-identical.
            # `palette_cycle`, not `list(self.palette)`: a `{category: color}`
            # palette would otherwise ship its category NAMES as colors.
            spec["palette"] = self.palette_cycle
        annotations = self._annotation_specs()
        if annotations:
            # Best-legend placement treats annotation geometry as first-class
            # visible ink, so compile it before the initial location is
            # resolved. The same list is then shipped unchanged below.
            spec["annotations"] = annotations
        extra_legends = getattr(self, "extra_legends", None)
        if extra_legends:
            spec["extra_legends"] = extra_legends
        if self.frame_sides is not None:
            spec["frame_sides"] = list(self.frame_sides)
        if self.colorbar_options:
            spec["colorbar"] = self.colorbar_options
        if self.show_modebar is False:
            spec["show_modebar"] = False
        export_options = getattr(self, "export_options", None)
        if export_options:
            spec["export"] = export_options
        if self.show_tooltip is False:
            spec["show_tooltip"] = False
        if self.padding is not None:
            spec["padding"] = list(self.padding)
        dom = self._dom_spec()
        if dom:
            spec["dom"] = dom
        if self.tooltip is not None:
            spec["tooltip"] = self.tooltip
        mark_style = self._mark_style_spec()
        if mark_style:
            spec["mark_style"] = mark_style
        interaction = self._interaction_spec()
        if interaction:
            spec["interaction"] = interaction
        if self.animation_options is not None:
            spec["animation"] = dict(self.animation_options)
        if self.legend_options:
            legend = dict(self.legend_options)
            auto_loc = (
                self.coords == "cartesian"
                and legend.get("anchor") is None
                and legend.get("loc") == "best"
            )
            if auto_loc or legend.get("loc") == "best":
                # Resolve only after the complete layout spec exists: padding,
                # colorbars, secondary axes, and merged DOM styles can all
                # change the measured plot or legend footprint.
                from ._legendfit import resolve_for_figure

                legend["loc"] = resolve_for_figure(self, spec, legend, rendered_columns=pw)
                if legend["loc"] == _validate.LEGEND_OUTSIDE_TOP:
                    # No in-plot position was empty, so the legend took the
                    # band above the plot. That is exact, not a first guess:
                    # `auto_loc` is only ever shipped with an in-plot `loc`, and
                    # the live renderer never moves a band legend back inside.
                    auto_loc = False
                if auto_loc:
                    # Static writers and the first browser frame receive one
                    # concrete decision. The live renderer retains the intent
                    # separately and can reconsider it after settled changes.
                    legend["auto_loc"] = "best"
            spec["legend"] = legend
        # Outside a build the layout is recomputed on demand, never stale.
        self._dodge_build_cache = None
        return spec

    @staticmethod
    def _transition_entry(
        entry: dict[str, Any],
        t: Trace,
        pw: "_PayloadWriter",
        sel: Optional[np.ndarray] = None,
        key_values: Optional[np.ndarray] = None,
    ) -> dict[str, Any]:
        """Attach bounded declarative transition metadata to one trace spec."""
        if t.animation is not None and "animation" not in entry:
            entry["animation"] = dict(t.animation)
        keys = t.transition_keys if key_values is None else key_values
        if keys is not None and entry.get("tier") != "direct":
            entry["animation_fallback"] = "snap:aggregate"
            return entry
        if keys is not None:
            values = keys if key_values is not None or sel is None else keys[sel]
            if len(values) == int(entry.get("n_marks", len(values))):
                if len(values) > MAX_ANIMATION_MATCH_ROWS:
                    entry["animation_fallback"] = "snap:key-limit"
                    return entry
                entry["keys"] = {
                    "lo": pw.ship_u32(values[:, 0]),
                    "hi": pw.ship_u32(values[:, 1]),
                }
            else:
                entry["animation_fallback"] = "index:key-count-mismatch"
        return entry

    def _emit_trace(
        self, t: Trace, pw: "_PayloadWriter", xr: tuple, yr: tuple, px_width: int
    ) -> dict[str, Any]:
        emitter = getattr(self, f"_emit_{t.kind}", None)
        if emitter is None:
            raise ValueError(f"no payload emitter for trace kind {t.kind!r}")
        return emitter(t, pw, xr, yr, px_width)

    def _base_entry(
        self, t: Trace, pw: "_PayloadWriter", xv: np.ndarray, yv: np.ndarray, tier: str, style: dict
    ) -> dict[str, Any]:
        """The shared spec skeleton for any xy trace that ships x/y geometry."""
        entry = {
            "id": t.id,
            "kind": t.kind,
            "name": t.name,
            "style": style,
            "tier": tier,
            "n_points": t.n_points,
            "n_marks": int(len(xv)),
            "x": pw.ship(xv, t.x, scale=self._axis_scale(t.x_axis)),
            "y": pw.ship(yv, t.y, scale=self._axis_scale(t.y_axis)),
            "x_axis": t.x_axis,
            "y_axis": t.y_axis,
        }
        if t.animation is not None:
            entry["animation"] = dict(t.animation)
        return entry

    @staticmethod
    def _finite_sel(t: Trace, xv: np.ndarray, yv: np.ndarray) -> np.ndarray | None:
        """Indices where x, y, and every continuous channel are finite, or
        None if nothing to drop.

        Non-finite (NaN or ±inf) never reaches a vertex buffer — it silently
        corrupts primitives, driver-dependently (§19). Zone maps count both as
        null for x/y, so those are scanned only when a null is present.

        A continuous color/size value that is NaN or ±inf has no place on its
        ramp either: the normalizers floor every non-finite input, so such a
        point used to draw in the domain-minimum color (+inf included). A mark
        whose color is undefined is not drawn — matplotlib's transparent "bad"
        color — and the same rows leave the pick/selection mapping, exactly as
        an x/y NaN does. Channels carry no zone maps, so each continuous
        channel is probed once with NumPy's vectorized `isfinite().all()`
        (cached on the channel, `channels.nonfinite_channel_arrays`) — about
        six times cheaper than the native multi-column scan on the all-finite
        common case, which would otherwise cost this first-payload path ~17%
        (CodSpeed `test_first_payload_scatter_continuous_channels`) — and only
        a channel that actually holds a non-finite value joins the native
        `valid_indices_f64` scan, which allocates row ids only for rejected
        rows. The density tier applies the same rule through
        `channels.finite_channel_rows`. Canonical keeps every row; real gap
        semantics (segment index list) arrive with validity bitmaps.
        """
        candidates = [values for col, values in ((t.x, xv), (t.y, yv)) if col.zone.null_count]
        candidates.extend(channels.nonfinite_channel_arrays(t, len(xv)))
        if not candidates:
            return None
        return kernels.valid_indices_f64(tuple(candidates))

    def _visible_mask_needed(
        self,
        t: Trace,
        *,
        prefiltered: bool,
        base_column: Optional[Column] = None,
    ) -> bool:
        """Whether `_log_visible_mask` can drop any row for this trace.

        The mask is three O(N) passes plus two N-byte temporaries, and on the
        common shape (linear axes, no nulls) it is provably all-True: zone maps
        count NaN *and* ±inf as null (§22/§19), so a null-free column has no
        row for `isfinite` to reject, and `prefiltered` rows already went
        through `_finite_sel`. Only a log axis (which additionally rejects
        non-positive values) or a baseline column outside the x/y zone maps can
        actually remove something.
        """
        if self._axis_scale(t.x_axis) == "log" or self._axis_scale(t.y_axis) == "log":
            return True
        if base_column is not None and base_column.zone.null_count:
            return True
        return not prefiltered and bool(t.x.zone.null_count or t.y.zone.null_count)

    def _log_visible_mask(
        self,
        t: Trace,
        xv: np.ndarray,
        yv: np.ndarray,
        base: Optional[np.ndarray] = None,
    ) -> np.ndarray:
        """Rows this trace may actually ship.

        Paired with `_visible_mask_needed`, which decides whether calling this
        can drop anything at all: **a new rejection rule here needs a matching
        condition there**, or the emitters will skip the mask on data it would
        now reject. (`tests/test_figure.py` pins one case per rule; the
        predicate going stale is otherwise silent.)
        """
        mask = np.isfinite(xv) & np.isfinite(yv)
        if self._axis_scale(t.x_axis) == "log":
            mask &= xv > 0
        if self._axis_scale(t.y_axis) == "log":
            mask &= yv > 0
            if base is not None:
                mask &= np.isfinite(base) & (base > 0)
        elif base is not None:
            mask &= np.isfinite(base)
        return mask

    def _binning_coords(
        self, axis_id: str, values: np.ndarray, bounds: tuple[float, float]
    ) -> tuple[np.ndarray, tuple[float, float]]:
        """Column values and window bounds in the axis's binning space.

        Nonlinear axes aggregate in scale coordinates (§28) so grid cells are
        uniform on screen; linear axes pass through untouched. Falls back to
        raw values when the transformed window degenerates (e.g. a log axis
        asked to bin a window that touches zero) — a uniform-in-data grid is
        better than no grid."""
        if self._axis_scale(axis_id) == "linear":
            return values, (float(bounds[0]), float(bounds[1]))
        c0, c1 = (float(v) for v in self._axis_coord(axis_id, bounds))
        if not (np.isfinite(c0) and np.isfinite(c1) and c1 > c0):
            return values, (float(bounds[0]), float(bounds[1]))
        return self._axis_coord(axis_id, values), (c0, c1)

    def _default_styled(self, t: Trace) -> dict[str, Any]:
        """Trace style dict with the per-trace palette default when no color
        was given — the one place this rule lives (was copy-pasted per kind).
        Cycles the figure's palette (`xy.theme(palette=...)`), which defaults
        to config.DEFAULT_PALETTE."""
        style = dict(t.style)
        if style.get("color") is None:
            style["color"] = self.palette_color(t.id)
        return style

    def _m4_decimate(
        self, t: Trace, xr: tuple, px_width: int, *arrays: np.ndarray
    ) -> tuple[str, tuple[np.ndarray, ...]]:
        """M4-decimate the parallel `arrays` (x first) when the trace is over
        the threshold; M4 already excludes non-finite within the window (§19).
        Returns `(tier, arrays)` — shared by the line and area emitters.

        On a nonlinear x axis the buckets are laid out in scale coordinates so
        each bucket covers a uniform strip of *screen*, not of raw data (§28);
        monotone transforms keep per-bucket min/max rows identical, so y stays
        raw and the gathered rows ship untransformed."""
        if self.coords == "polar":
            # M4 buckets on a monotonic screen-x column. Under polar the x
            # column is an angle: a spiral revisits the same screen columns and
            # a multi-turn series is not monotonic at all, so the buckets carry
            # no screen meaning. Ship direct until polar-aware decimation
            # exists (spec/design/polar-axes.md §7).
            return "direct", arrays
        if t.n_points <= DECIMATION_THRESHOLD:
            return "direct", arrays
        eps = float(np.finfo(np.float64).eps)
        mx, (m0, m1) = self._binning_coords(t.x_axis, arrays[0], xr)
        if mx is not arrays[0]:
            idx = kernels.m4_indices(mx, arrays[1], m0, m1 + eps, px_width)
            return "decimated", tuple(a[idx] for a in arrays)
        if len(arrays) == 2:
            selected = _native.m4_points(arrays[0], arrays[1], xr[0], xr[1] + eps, px_width)
            return "decimated", selected
        idx = kernels.m4_indices(arrays[0], arrays[1], xr[0], xr[1] + eps, px_width)
        if len(idx):
            return "decimated", tuple(a[idx] for a in arrays)
        return "decimated", tuple(a[:0] for a in arrays)

    def _emit_line(
        self, t: Trace, pw: "_PayloadWriter", xr: tuple, yr: tuple, px_width: int
    ) -> dict[str, Any]:
        tier, (xv, yv) = self._m4_decimate(t, xr, px_width, t.x.values, t.y.values)
        sel = None
        if tier == "direct":
            sel = self._finite_sel(t, xv, yv)
            if sel is not None:
                xv, yv = xv[sel], yv[sel]
        if len(xv) and self._visible_mask_needed(t, prefiltered=sel is not None):
            finite = self._log_visible_mask(t, xv, yv)
            if not bool(np.all(finite)):
                sel = np.flatnonzero(finite) if sel is None else sel[finite]
                xv, yv = xv[finite], yv[finite]
        entry = self._base_entry(t, pw, xv, yv, tier, self._default_styled(t))
        if tier == "decimated":
            # Record the px width this M4 pass was computed for (§28): the
            # client uses it to skip an at-home re-request that would only
            # recompute the same windows after a streaming append.
            entry["decimation_px"] = int(px_width)
        # Attach direct keys in the same finite/log-filtered row order.
        if t.transition_keys is not None:
            self._transition_entry(entry, t, pw, sel)
        return entry

    def _emit_area(
        self, t: Trace, pw: "_PayloadWriter", xr: tuple, yr: tuple, px_width: int
    ) -> dict[str, Any]:
        if t.base is None:
            raise ValueError("area trace missing baseline column")
        tier, (xv, yv, bv) = self._m4_decimate(
            t, xr, px_width, t.x.values, t.y.values, t.base.values
        )
        sel = None
        if self._visible_mask_needed(t, prefiltered=False, base_column=t.base):
            sel = np.flatnonzero(self._log_visible_mask(t, xv, yv, bv))
            if len(sel) != len(xv):
                xv, yv, bv = xv[sel], yv[sel], bv[sel]
        entry = self._base_entry(t, pw, xv, yv, tier, self._default_styled(t))
        if tier == "decimated":
            entry["decimation_px"] = int(px_width)
        if t.transition_keys is not None:
            self._transition_entry(entry, t, pw, sel)
        entry["base"] = pw.ship(bv, t.base, scale=self._axis_scale(t.y_axis))
        return entry

    def _emit_error_band(
        self, t: Trace, pw: "_PayloadWriter", xr: tuple, yr: tuple, px_width: int
    ) -> dict[str, Any]:
        return self._emit_area(t, pw, xr, yr, px_width)

    def _emit_scatter(
        self, t: Trace, pw: "_PayloadWriter", xr: tuple, yr: tuple, px_width: int
    ) -> dict[str, Any]:
        if t.use_density() and self.coords != "polar":
            # Polar forces direct: density bins an axis-aligned (x, y) grid,
            # and equal (theta, r) bins near the origin cover far fewer pixels,
            # so uniform data would render centre-concentrated. Trace.use_density
            # has no Figure reference, so the chart-level flag is applied here at
            # the call site (spec/design/polar-axes.md §7).
            t.shipped_sel = None  # no per-point marks, no pick mapping
            t.drill_mode = False  # full view: density until a zoom drills in
            entry = self._density_trace_spec(t, xr, yr, *DENSITY_GRID, pw)
            return self._transition_entry(entry, t, pw)
        xv, yv = t.x.values, t.y.values
        sel = self._finite_sel(t, xv, yv)
        if sel is not None:
            xv, yv = xv[sel], yv[sel]
        if len(xv) and self._visible_mask_needed(t, prefiltered=sel is not None):
            visible = self._log_visible_mask(t, xv, yv)
            if not bool(np.all(visible)):
                sel = np.flatnonzero(visible) if sel is None else sel[visible]
                xv, yv = xv[visible], yv[visible]
        if t.dodge is not None:
            # Ship the dodged layout (scatter dodge contract): the offsets are
            # resolved here, once, so every renderer draws the same column.
            offsets = self._dodge_layout(t, px_width)
            shifted = offsets if sel is None else offsets[sel]
            if t.dodge["axis"] == "y":
                yv = yv + shifted
            else:
                xv = xv + shifted
            entry = self._base_entry(t, pw, xv, yv, "direct", dict(t.style))
            entry["dodge"] = dict(t.dodge)
        else:
            entry = self._base_entry(t, pw, xv, yv, "direct", dict(t.style))
        if t.transition_keys is not None:
            self._transition_entry(entry, t, pw, sel)
        entry["color"], entry["size"] = self._ship_channels(t, sel, pw.ship_scalar, pw.ship_u8)
        self._ship_trace_styles(entry, t, sel, pw)
        self._ship_row_text(entry, t, sel)
        t.shipped_sel = sel  # pick/selection translation (§17)
        return entry

    def _nominal_plot_size(self, px_width: int) -> tuple[float, float]:
        """The plot rect a payload build lays out against, in CSS px.

        Pixel-dependent layouts resolved at build time (the scatter dodge)
        need one deterministic pixel scale before any renderer has measured
        its gutters. Concrete figure sizes minus the authored padding (or the
        exporters' default gutters) give it; a fluid dimension uses the
        exporters' own fallback (900 x 420, `_svg.layout`), so a fluid chart
        dodges exactly as its static export draws it.
        """
        del px_width  # the decimation width is a budget, not a layout
        from ._svg import _title_room, _title_wrap_width  # noqa: PLC0415

        width = self.width if isinstance(self.width, (int, float)) else 900
        height = self.height if isinstance(self.height, (int, float)) else 420
        # The same default gutters as `_svg.layout`, compact ones included.
        compact = float(width) < 520
        pad = self.padding
        if isinstance(pad, (list, tuple)) and len(pad) == 4:
            top, right, bottom, left = (float(v) for v in pad)
        elif compact:
            top, right, bottom, left = 6.0, 8.0, 36.0, 46.0
        else:
            top, right, bottom, left = 10.0, 14.0, 42.0, 62.0
        # The title band is reserved before the plot, exactly as layout does.
        # Measured axis rooms, colorbars and outside legends are not known
        # until the spec exists; they stay the recorded approximation (§28).
        chrome = {
            "title": self.title,
            "title_options": list(getattr(self, "title_options", None) or []),
            "dom": {"styles": dict(getattr(self, "chrome_styles", None) or {})},
        }
        top += _title_room(chrome, compact, _title_wrap_width(width, left, right))
        return max(40.0, float(width) - left - right), max(40.0, float(height) - top - bottom)

    def _dodge_layout(self, t: Trace, px_width: int) -> np.ndarray:
        """Canonical-row dodge offsets for a scatter trace, in lane data units.

        Memoized for the duration of one payload build (`_dodge_build_cache`,
        reset by `_payload_spec`): the scatter emitter and every links trace
        anchored to it ask for the same layout.
        """
        cache = getattr(self, "_dodge_build_cache", None)
        if cache is not None and t.id in cache:
            return cache[t.id]
        offsets = self._compute_dodge_layout(t, px_width)
        if cache is not None:
            cache[t.id] = offsets
        return offsets

    def _compute_dodge_layout(self, t: Trace, px_width: int) -> np.ndarray:
        assert t.dodge is not None
        lane_dim = t.dodge["axis"]
        lane_axis = t.y_axis if lane_dim == "y" else t.x_axis
        run_axis = t.x_axis if lane_dim == "y" else t.y_axis
        if self._axis_kind(lane_axis) != "category":
            raise ValueError(
                f"scatter dodge={lane_dim!r} needs a categorical {lane_dim} axis; "
                f"axis {lane_axis!r} is {self._axis_kind(lane_axis)}"
            )
        plot_w, plot_h = self._nominal_plot_size(px_width)
        lane_px, run_px = (plot_h, plot_w) if lane_dim == "y" else (plot_w, plot_h)
        lane_range = self._range(lane_axis)
        run_lo, run_hi = (float(v) for v in self._axis_coord(run_axis, list(self._range(run_axis))))
        lane_span = abs(float(lane_range[1]) - float(lane_range[0]))
        run_span = abs(run_hi - run_lo)
        if not (lane_span > 0 and run_span > 0):
            return np.zeros(t.n_points)
        ascending = float(lane_range[1]) > float(lane_range[0])
        # Screen y grows downward, so an ascending y axis draws larger lanes
        # higher; screen x grows rightward with an ascending x axis.
        sign = (1.0 if ascending else -1.0) * (-1.0 if lane_dim == "y" else 1.0)
        lane_col = t.y if lane_dim == "y" else t.x
        run_col = t.x if lane_dim == "y" else t.y
        return _dodge.dodge_offsets(
            self._axis_coord(run_axis, run_col.values),
            lane_col.values,
            _dodge.size_diameters(t.size_ch, t.n_points),
            run_px_per_unit=run_px / run_span,
            lane_px_per_unit=lane_px / lane_span,
            spread=float(t.dodge["spread"]),
            lane_screen_sign=sign,
        )

    def _emit_hexbin(
        self, t: Trace, pw: "_PayloadWriter", xr: tuple, yr: tuple, px_width: int
    ) -> dict[str, Any]:
        del xr, yr, px_width
        xv, yv = t.x.values, t.y.values
        sel = self._finite_sel(t, xv, yv)
        if sel is not None:
            xv, yv = xv[sel], yv[sel]
        # Cells ship as centers plus one scalar color value. Every hexagon
        # shares the same geometry (style hex_dx/hex_dy), so each renderer
        # expands the six-triangle fan locally and the wire cost stays
        # O(cells), not O(cells x vertices x channels) (§29).
        entry = {
            "id": t.id,
            "kind": t.kind,
            "name": t.name,
            "style": self._default_styled(t),
            "tier": "direct",
            "n_points": t.n_points,
            "n_marks": int(len(xv)),
            "x_axis": t.x_axis,
            "y_axis": t.y_axis,
            "x": pw.ship_values(xv, scale=self._axis_scale(t.x_axis)),
            "y": pw.ship_values(yv, scale=self._axis_scale(t.y_axis)),
        }
        entry["color"], _size = self._ship_channels(t, sel, pw.ship_scalar, pw.ship_u8)
        return entry

    def _emit_histogram(
        self, t: Trace, pw: "_PayloadWriter", xr: tuple, yr: tuple, px_width: int
    ) -> dict[str, Any]:
        return self._emit_rect(t, pw, xr, yr, px_width)

    def _emit_bar(
        self, t: Trace, pw: "_PayloadWriter", xr: tuple, yr: tuple, px_width: int
    ) -> dict[str, Any]:
        return self._emit_bar_compact(t, pw, xr, yr, px_width)

    def _emit_column(
        self, t: Trace, pw: "_PayloadWriter", xr: tuple, yr: tuple, px_width: int
    ) -> dict[str, Any]:
        return self._emit_bar_compact(t, pw, xr, yr, px_width)

    def _emit_heatmap(
        self, t: Trace, pw: "_PayloadWriter", xr: tuple, yr: tuple, px_width: int
    ) -> dict[str, Any]:
        del xr, yr, px_width
        if t.grid is None or t.grid_shape is None:
            raise ValueError("heatmap trace missing grid column")
        rows, cols = t.grid_shape
        if t.rgba_grid is not None:
            return {
                "id": t.id,
                "kind": "heatmap",
                "name": t.name,
                "style": dict(t.style),
                "tier": "direct",
                "n_points": t.n_points,
                "n_marks": int(rows * cols),
                "x_axis": t.x_axis,
                "y_axis": t.y_axis,
                "heatmap": {
                    "rgba_bufs": [pw.ship_scalar(column.values) for column in t.rgba_grid],
                    "w": int(cols),
                    "h": int(rows),
                    "x_range": list(t.style["x_range"]),
                    "y_range": list(t.style["y_range"]),
                },
            }
        domain = tuple(t.style["domain"])
        if pw.borrow_heatmaps:
            buffer_index = pw.borrow_f64(t.grid.values)
            encoding = "canonical-f64"
        else:
            norm = kernels.normalize_f32(t.grid.values, domain, nonfinite="nan")
            buffer_index = pw.ship_scalar(norm)
            encoding = None
        cmap = t.style.get("colormap", channels.DEFAULT_COLORMAP)
        return {
            "id": t.id,
            "kind": "heatmap",
            "name": t.name,
            "style": dict(t.style),
            "tier": "direct",
            "n_points": t.n_points,
            "n_marks": int(rows * cols),
            "x_axis": t.x_axis,
            "y_axis": t.y_axis,
            "heatmap": {
                "buf": buffer_index,
                "w": int(cols),
                "h": int(rows),
                "x_range": list(t.style["x_range"]),
                "y_range": list(t.style["y_range"]),
                "colormap": cmap,
                "domain": list(domain),
                **({"enc": encoding} if encoding is not None else {}),
            },
            "color": {"mode": "continuous", "colormap": cmap, "domain": list(domain)},
        }

    def _emit_box(
        self, t: Trace, pw: "_PayloadWriter", xr: tuple, yr: tuple, px_width: int
    ) -> dict[str, Any]:
        return self._emit_rect(t, pw, xr, yr, px_width)

    def _emit_violin(
        self, t: Trace, pw: "_PayloadWriter", xr: tuple, yr: tuple, px_width: int
    ) -> dict[str, Any]:
        return self._emit_rect(t, pw, xr, yr, px_width)

    def _emit_segments(
        self, t: Trace, pw: "_PayloadWriter", xr: tuple, yr: tuple, px_width: int
    ) -> dict[str, Any]:
        del xr, yr
        if t.x0 is None or t.x1 is None or t.y0 is None or t.y1 is None:
            raise ValueError(f"{t.kind} trace missing segment columns")
        x0v, x1v, y0v, y1v = t.x0.values, t.x1.values, t.y0.values, t.y1.values
        tier = "direct"
        source_sel: Optional[np.ndarray] = None
        segment_sources: Optional[np.ndarray] = None
        segment_roles: Optional[np.ndarray] = None
        if t.kind == "errorbar" and t.count:
            # Segments ship grouped by role, count per group: 3 groups with
            # caps (main + two cap blocks), 1 without. Decimate per point
            # across every group so caps stay attached to their bars.
            seg_per, remainder = divmod(len(x0v), t.count)
            if remainder == 0 and seg_per >= 1:
                segment_sources = np.tile(np.arange(t.count, dtype=np.int64), seg_per)
                segment_roles = np.repeat(np.arange(seg_per, dtype=np.uint32), t.count)
            max_groups = max(1024, int(px_width) * 4)
            if remainder == 0 and seg_per >= 1 and t.count > max_groups:
                chosen = np.linspace(0, t.count - 1, max_groups, dtype=np.int64)
                indices = np.concatenate([chosen + k * t.count for k in range(seg_per)])
                x0v, x1v, y0v, y1v = x0v[indices], x1v[indices], y0v[indices], y1v[indices]
                source_sel = indices
                if segment_sources is not None and segment_roles is not None:
                    segment_sources = segment_sources[indices]
                    segment_roles = segment_roles[indices]
                tier = "decimated"
        elif t.kind == "stem" and len(x0v) > max(1024, int(px_width) * 4):
            chosen = np.linspace(0, len(x0v) - 1, max(1024, int(px_width) * 4), dtype=np.int64)
            x0v, x1v, y0v, y1v = x0v[chosen], x1v[chosen], y0v[chosen], y1v[chosen]
            source_sel = chosen
            tier = "decimated"
        finite_sel = self._rect_finite_sel(t, x0v, x1v, y0v, y1v)
        if finite_sel is not None:
            x0v, x1v, y0v, y1v = (
                x0v[finite_sel],
                x1v[finite_sel],
                y0v[finite_sel],
                y1v[finite_sel],
            )
            source_sel = finite_sel if source_sel is None else source_sel[finite_sel]
            if segment_sources is not None and segment_roles is not None:
                segment_sources = segment_sources[finite_sel]
                segment_roles = segment_roles[finite_sel]
        entry = {
            "id": t.id,
            "kind": t.kind,
            "name": t.name,
            "style": self._default_styled(t),
            "tier": tier,
            "n_points": t.n_points,
            "n_marks": int(len(x0v)),
            "x_axis": t.x_axis,
            "y_axis": t.y_axis,
            "x0": pw.ship(x0v, t.x0, scale=self._axis_scale(t.x_axis)),
            "x1": pw.ship(x1v, t.x1, scale=self._axis_scale(t.x_axis)),
            "y0": pw.ship(y0v, t.y0, scale=self._axis_scale(t.y_axis)),
            "y1": pw.ship(y1v, t.y1, scale=self._axis_scale(t.y_axis)),
        }
        if t.color_ch is not None:
            entry["color"], _size = self._ship_channels(t, source_sel, pw.ship_scalar, pw.ship_u8)
        self._ship_trace_styles(entry, t, source_sel, pw)
        key_values = None
        if (
            tier == "direct"
            and t.transition_keys is not None
            and segment_sources is not None
            and segment_roles is not None
        ):
            # An errorbar point expands into independently rendered main/cap
            # segments. Derive a stable role-qualified key so the browser can
            # key-match those segments without duplicate identities.
            key_values = np.array(t.transition_keys[segment_sources], copy=True)
            key_values[:, 0] ^= segment_roles * np.uint32(0x9E3779B9)
            key_values[:, 1] ^= segment_roles * np.uint32(0x85EBCA6B)
            if len(np.unique(key_values, axis=0)) != len(key_values):
                raise ValueError("errorbar role-qualified animation key collision")
        return self._transition_entry(entry, t, pw, source_sel, key_values)

    def _axis_value(self, axis_id: str, coords: np.ndarray) -> np.ndarray:
        """Inverse of `_axis_coord`: axis-transformed coordinates → data."""
        scale = self._axis_scale(axis_id)
        if scale == "log":
            return np.power(10.0, coords)
        if scale == "symlog":
            constant = float(self.axis_options.get(axis_id, {}).get("constant") or 1.0)
            return np.sign(coords) * constant * np.expm1(np.abs(coords))
        return coords

    def _link_dodge_anchors(
        self, t: Trace, xs: list[np.ndarray], ys: list[np.ndarray], px_width: int
    ) -> None:
        """Move link endpoints that sit exactly on a dodged scatter point.

        A link drawn to a point the dodge moved must still touch it, so every
        endpoint whose (x, y) equals a dodged point of the same axes takes
        that point's offset. The first matching canonical row wins — a centred
        member whose offset is 0 included, so a later duplicate never claims
        the endpoint. Every endpoint is matched against its ORIGINAL
        coordinates once, across all dodged scatters, so a shift applied for
        one scatter can never make it match another. Vectorized: a sorted-key
        lookup per scatter, no per-endpoint Python loop. In place.
        """
        originals = [(xv.copy(), yv.copy()) for xv, yv in zip(xs, ys, strict=True)]
        claimed = [np.zeros(len(xv), dtype=bool) for xv in xs]
        for s in self.traces:
            if s.kind != "scatter" or s.dodge is None or s.hidden:
                continue
            if s.x_axis != t.x_axis or s.y_axis != t.y_axis:
                continue
            # No early exit on an all-zero layout: its points still claim
            # their endpoints first (first-match rule), so a later dodged
            # scatter cannot move an endpoint off them.
            offsets = self._dodge_layout(s, px_width)
            px, py = s.x.values, s.y.values
            valid = np.flatnonzero(np.isfinite(px) & np.isfinite(py))
            if not len(valid):
                continue
            # Sort by (x, y, row) so the first canonical row of a duplicated
            # point is the first entry of its run.
            order = valid[np.lexsort((valid, py[valid], px[valid]))]
            kx, ky = px[order], py[order]
            first = np.ones(len(order), dtype=bool)
            first[1:] = (kx[1:] != kx[:-1]) | (ky[1:] != ky[:-1])
            kx, ky, rows = kx[first], ky[first], order[first]
            lane_y = s.dodge["axis"] == "y"
            pair = np.dtype([("x", np.float64), ("y", np.float64)])
            keys = np.empty(len(kx), dtype=pair)
            keys["x"], keys["y"] = kx, ky
            for (ox, oy), xv, yv, taken in zip(originals, xs, ys, claimed, strict=True):
                probe = np.empty(len(ox), dtype=pair)
                probe["x"], probe["y"] = ox, oy
                # Lexicographic (x, y) search: structured arrays compare
                # field by field, matching the lexsort above.
                at = np.minimum(np.searchsorted(keys, probe), len(keys) - 1)
                hit = ~taken & (kx[at] == ox) & (ky[at] == oy)
                if not hit.any():
                    continue
                shift = offsets[rows[at[hit]]]
                if lane_y:
                    yv[hit] = oy[hit] + shift
                else:
                    xv[hit] = ox[hit] + shift
                taken |= hit

    def _emit_links(
        self, t: Trace, pw: "_PayloadWriter", xr: tuple, yr: tuple, px_width: int
    ) -> dict[str, Any]:
        """Ship curved links as flattened instanced segments (link geometry contract).

        Each row's cubic is evaluated here, once, in axis-transformed space
        and mapped back to data values, so the browser's segment program and
        both static exporters consume one flattening: `_linkgeom.LINK_STEPS` segments
        per link (one for a straight chord), row-major. `link.steps` lets every consumer regroup them
        into rows (hover reports the row; exporters draw one path per row).
        """
        del xr, yr
        if t.x0 is None or t.x1 is None or t.y0 is None or t.y1 is None:
            raise ValueError("links trace missing endpoint columns")
        x0v, x1v = t.x0.values.copy(), t.x1.values.copy()
        y0v, y1v = t.y0.values.copy(), t.y1.values.copy()
        self._link_dodge_anchors(t, [x0v, x1v], [y0v, y1v], px_width)
        cx0, cx1 = self._axis_coord(t.x_axis, x0v), self._axis_coord(t.x_axis, x1v)
        cy0, cy1 = self._axis_coord(t.y_axis, y0v), self._axis_coord(t.y_axis, y1v)
        rows = interaction.link_rows(cx0, cx1, cy0, cy1)
        sel = None if len(rows) == len(cx0) else rows
        curve = str(t.style.get("curve", "vertical"))
        bend = float(t.style.get("bend", 0.5))
        steps = 1 if curve == "straight" else _linkgeom.LINK_STEPS
        px, py = _linkgeom.link_points(
            cx0[rows], cy0[rows], cx1[rows], cy1[rows], curve=curve, bend=bend, steps=steps
        )
        # px/py are (rows, steps + 1) polylines; segment k joins k → k + 1.
        sx0 = self._axis_value(t.x_axis, px[:, :-1].reshape(-1))
        sx1 = self._axis_value(t.x_axis, px[:, 1:].reshape(-1))
        sy0 = self._axis_value(t.y_axis, py[:, :-1].reshape(-1))
        sy1 = self._axis_value(t.y_axis, py[:, 1:].reshape(-1))
        source_sel = np.repeat(rows, steps)
        style = self._default_styled(t)
        entry = {
            "id": t.id,
            "kind": t.kind,
            "name": t.name,
            "style": style,
            # Always direct: links are drawn one stroke per row (§28).
            "tier": "direct",
            "n_points": t.n_points,
            "n_marks": int(len(sx0)),
            "x_axis": t.x_axis,
            "y_axis": t.y_axis,
            # The flattened chords span the curve, not the endpoint columns:
            # a bent link (or x0=0 -> x1=1e40) puts values outside either
            # column's bounds, so each encodes against its own derived bounds
            # (§19: finite f64 must never overflow to f32 inf).
            "x0": pw.ship_values(sx0, kind=t.x0.kind, scale=self._axis_scale(t.x_axis)),
            "x1": pw.ship_values(sx1, kind=t.x1.kind, scale=self._axis_scale(t.x_axis)),
            "y0": pw.ship_values(sy0, kind=t.y0.kind, scale=self._axis_scale(t.y_axis)),
            "y1": pw.ship_values(sy1, kind=t.y1.kind, scale=self._axis_scale(t.y_axis)),
            "link": {"curve": curve, "bend": bend, "steps": steps, "rows": int(len(rows))},
        }
        if t.color_ch is not None:
            entry["color"], _size = self._ship_channels(t, source_sel, pw.ship_scalar, pw.ship_u8)
        self._ship_trace_styles(entry, t, source_sel, pw)
        # Hover reports link rows, never flattened sub-segments; translate
        # those through the dropped non-finite rows like any shipped index.
        t.shipped_sel = sel
        t.row_mapping_ready = True
        if t.animation is not None:
            entry["animation"] = dict(t.animation)
        return entry

    def _emit_ribbon(
        self, t: Trace, pw: "_PayloadWriter", xr: tuple, yr: tuple, px_width: int
    ) -> dict[str, Any]:
        """Ship a flow band: two faces on x, four span edges on y, two paints.

        The six geometry slots are saturated (ribbon geometry contract), so the
        target span's y values ride in the `x`/`y` slots and must be shipped on
        the **y** scale, not the x one — the single easiest thing to get wrong
        here, and it would place every ribbon's far end at the wrong height.
        """
        del xr, yr, px_width
        if t.x0 is None or t.x1 is None or t.y0 is None or t.y1 is None:
            raise ValueError("ribbon trace missing geometry columns")
        columns = (t.x0, t.x1, t.y0, t.y1, t.x, t.y)
        arrays = [column.values for column in columns]
        candidates = [
            array for column, array in zip(columns, arrays, strict=True) if column.zone.null_count
        ]
        sel_arg = kernels.valid_indices_f64(tuple(candidates)) if candidates else None
        if sel_arg is not None:
            arrays = [array[sel_arg] for array in arrays]
        x0v, x1v, slo, shi, tlo, thi = arrays
        xs, ys = self._axis_scale(t.x_axis), self._axis_scale(t.y_axis)
        entry = {
            "id": t.id,
            "kind": t.kind,
            "name": t.name,
            "style": self._default_styled(t),
            # Always direct: a flow diagram is small-N by nature, and neither
            # decimation nor a density tier means anything for a band (§28).
            "tier": "direct",
            "n_points": t.n_points,
            "n_marks": int(len(x0v)),
            "x_axis": t.x_axis,
            "y_axis": t.y_axis,
            "x0": pw.ship(x0v, t.x0, scale=xs),
            "x1": pw.ship(x1v, t.x1, scale=xs),
            "y0": pw.ship(slo, t.y0, scale=ys),
            "y1": pw.ship(shi, t.y1, scale=ys),
            "target_y0": pw.ship(tlo, t.x, scale=ys),
            "target_y1": pw.ship(thi, t.y, scale=ys),
        }
        if t.color_ch is not None:
            entry["color"], _size = self._ship_channels(t, sel_arg, pw.ship_scalar, pw.ship_u8)
        if t.color2_ch is not None:
            entry["color_target"] = channels.ship_color_channel(
                t.color2_ch, sel_arg, pw.ship_scalar, pw.ship_u8
            )
        if t.tooltip_rows is not None:
            if len(t.tooltip_rows) != t.n_points:
                raise ValueError(
                    "ribbon tooltip rows must match ribbon geometry "
                    f"({len(t.tooltip_rows)} != {t.n_points})"
                )
            indices = range(len(t.tooltip_rows)) if sel_arg is None else (int(i) for i in sel_arg)
            entry["tooltip_rows"] = [dict(t.tooltip_rows[i]) for i in indices]
        self._ship_trace_styles(entry, t, sel_arg, pw)
        return self._transition_entry(entry, t, pw, sel_arg)

    def _emit_funnel(
        self, t: Trace, pw: "_PayloadWriter", xr: tuple, yr: tuple, px_width: int
    ) -> dict[str, Any]:
        """Ship funnel segments: per-stage symmetric quads plus semantics.

        Slot mapping (funnel geometry contract): the stage-axis edges ride the
        stage dimension's edge pair, the leading cross edges ride the other
        pair, and the generic x/y slots carry the TRAILING cross edges — both
        on the CROSS axis scale. Orientation decides which axis is which, so
        the wire re-labels the six columns semantically (`pos0`/`pos1`,
        `lo0`/`hi0`, `lo1`/`hi1`) and renderers never see the slot trick.
        """
        del xr, yr, px_width
        if t.x0 is None or t.x1 is None or t.y0 is None or t.y1 is None:
            raise ValueError("funnel trace missing geometry columns")
        orientation = str(t.style.get("orientation", "vertical"))
        xs, ys = self._axis_scale(t.x_axis), self._axis_scale(t.y_axis)
        if orientation == "vertical":
            pos0, pos1, pos_scale = t.y0, t.y1, ys
            lo0, hi0, cross_scale = t.x0, t.x1, xs
        elif orientation == "horizontal":
            pos0, pos1, pos_scale = t.x0, t.x1, xs
            lo0, hi0, cross_scale = t.y0, t.y1, ys
        else:
            raise ValueError(f"unknown funnel orientation {orientation!r}")
        lo1, hi1 = t.x, t.y
        entry = {
            "id": t.id,
            "kind": t.kind,
            "name": t.name,
            "style": self._default_styled(t),
            # Always direct: a funnel is small-N by nature — one quad per
            # stage — and neither decimation nor a density tier means
            # anything for it (§28).
            "tier": "direct",
            "n_points": t.n_points,
            "n_marks": int(len(pos0.values)),
            "x_axis": t.x_axis,
            "y_axis": t.y_axis,
            "orientation": orientation,
            "pos0": pw.ship(pos0.values, pos0, scale=pos_scale),
            "pos1": pw.ship(pos1.values, pos1, scale=pos_scale),
            "lo0": pw.ship(lo0.values, lo0, scale=cross_scale),
            "hi0": pw.ship(hi0.values, hi0, scale=cross_scale),
            "lo1": pw.ship(lo1.values, lo1, scale=cross_scale),
            "hi1": pw.ship(hi1.values, hi1, scale=cross_scale),
        }
        if t.color_ch is not None:
            entry["color"], _size = self._ship_channels(t, None, pw.ship_scalar, pw.ship_u8)
        if t.tooltip_rows is not None:
            if len(t.tooltip_rows) != t.n_points:
                raise ValueError(
                    "funnel tooltip rows must match funnel geometry "
                    f"({len(t.tooltip_rows)} != {t.n_points})"
                )
            entry["tooltip_rows"] = [dict(row) for row in t.tooltip_rows]
        self._ship_trace_styles(entry, t, None, pw)
        return self._transition_entry(entry, t, pw, None)

    def _emit_triangle_mesh(
        self, t: Trace, pw: "_PayloadWriter", xr: tuple, yr: tuple, px_width: int
    ) -> dict[str, Any]:
        del xr, yr, px_width
        if t.x0 is None or t.x1 is None or t.y0 is None or t.y1 is None:
            raise ValueError("triangle_mesh trace missing geometry columns")
        x0v, x1v, x2v = t.x0.values, t.x1.values, t.x.values
        y0v, y1v, y2v = t.y0.values, t.y1.values, t.y.values
        geometry = (t.x0, t.x1, t.x, t.y0, t.y1, t.y)
        values = (x0v, x1v, x2v, y0v, y1v, y2v)
        candidates = [
            array for column, array in zip(geometry, values, strict=True) if column.zone.null_count
        ]
        if t.color_ch is not None and t.color_ch.mode == "continuous":
            if t.color_ch.values is None:
                raise ValueError("triangle_mesh continuous color channel missing values")
            candidates.append(t.color_ch.values)
        sel_arg = kernels.valid_indices_f64(tuple(candidates)) if candidates else None
        if sel_arg is not None:
            x0v, x1v, x2v = x0v[sel_arg], x1v[sel_arg], x2v[sel_arg]
            y0v, y1v, y2v = y0v[sel_arg], y1v[sel_arg], y2v[sel_arg]
        entry = {
            "id": t.id,
            "kind": t.kind,
            "name": t.name,
            "style": self._default_styled(t),
            "tier": "direct",
            "n_points": t.n_points,
            "n_marks": int(len(x0v)),
            "x_axis": t.x_axis,
            "y_axis": t.y_axis,
            "x0": pw.ship(x0v, t.x0, scale=self._axis_scale(t.x_axis)),
            "x1": pw.ship(x1v, t.x1, scale=self._axis_scale(t.x_axis)),
            "x2": pw.ship(x2v, t.x, scale=self._axis_scale(t.x_axis)),
            "y0": pw.ship(y0v, t.y0, scale=self._axis_scale(t.y_axis)),
            "y1": pw.ship(y1v, t.y1, scale=self._axis_scale(t.y_axis)),
            "y2": pw.ship(y2v, t.y, scale=self._axis_scale(t.y_axis)),
        }
        if t.color_ch is not None:
            entry["color"], _size = self._ship_channels(t, sel_arg, pw.ship_scalar, pw.ship_u8)
        self._ship_trace_styles(entry, t, sel_arg, pw)
        return self._transition_entry(entry, t, pw, sel_arg)

    def _emit_errorbar(
        self, t: Trace, pw: "_PayloadWriter", xr: tuple, yr: tuple, px_width: int
    ) -> dict[str, Any]:
        return self._emit_segments(t, pw, xr, yr, px_width)

    def _emit_stem(
        self, t: Trace, pw: "_PayloadWriter", xr: tuple, yr: tuple, px_width: int
    ) -> dict[str, Any]:
        return self._emit_segments(t, pw, xr, yr, px_width)

    def _emit_box_whisker(
        self, t: Trace, pw: "_PayloadWriter", xr: tuple, yr: tuple, px_width: int
    ) -> dict[str, Any]:
        return self._emit_segments(t, pw, xr, yr, px_width)

    def _emit_box_median(
        self, t: Trace, pw: "_PayloadWriter", xr: tuple, yr: tuple, px_width: int
    ) -> dict[str, Any]:
        return self._emit_segments(t, pw, xr, yr, px_width)

    def _emit_contour(
        self, t: Trace, pw: "_PayloadWriter", xr: tuple, yr: tuple, px_width: int
    ) -> dict[str, Any]:
        return self._emit_segments(t, pw, xr, yr, px_width)

    def _emit_rect(
        self, t: Trace, pw: "_PayloadWriter", xr: tuple, yr: tuple, px_width: int
    ) -> dict[str, Any]:
        del xr, yr, px_width
        if t.x0 is None or t.x1 is None or t.y0 is None or t.y1 is None:
            raise ValueError(f"{t.kind} trace missing rectangle columns")
        x0v, x1v, y0v, y1v = t.x0.values, t.x1.values, t.y0.values, t.y1.values
        sel_arg = self._rect_finite_sel(t, x0v, x1v, y0v, y1v)
        if sel_arg is not None:
            x0v, x1v, y0v, y1v = x0v[sel_arg], x1v[sel_arg], y0v[sel_arg], y1v[sel_arg]
        style = self._default_styled(t)
        entry = {
            "id": t.id,
            "kind": t.kind,
            "name": t.name,
            "style": style,
            "tier": "direct",
            "n_points": t.n_points,
            "n_marks": int(len(x0v)),
            "x_axis": t.x_axis,
            "y_axis": t.y_axis,
            "x0": pw.ship(x0v, t.x0, scale=self._axis_scale(t.x_axis)),
            "x1": pw.ship(x1v, t.x1, scale=self._axis_scale(t.x_axis)),
            "y0": pw.ship(y0v, t.y0, scale=self._axis_scale(t.y_axis)),
            "y1": pw.ship(y1v, t.y1, scale=self._axis_scale(t.y_axis)),
        }
        if t.color_ch is not None:
            entry["color"], _size = self._ship_channels(t, sel_arg, pw.ship_scalar, pw.ship_u8)
        self._ship_trace_styles(entry, t, sel_arg, pw)
        self._ship_row_text(entry, t, sel_arg)
        # Shipped rect → canonical row, so a pick (and its `key`) after a
        # dropped NaN segment names the right row (§17).
        t.shipped_sel = sel_arg
        t.row_mapping_ready = True
        return self._transition_entry(entry, t, pw, sel_arg)

    def _emit_bar_compact(
        self, t: Trace, pw: "_PayloadWriter", xr: tuple, yr: tuple, px_width: int
    ) -> dict[str, Any]:
        del xr, yr, px_width
        if t.x0 is None or t.x1 is None or t.y0 is None or t.y1 is None:
            raise ValueError(f"{t.kind} trace missing bar columns")

        x0v, x1v, y0v, y1v = t.x0.values, t.x1.values, t.y0.values, t.y1.values
        sel_arg = self._rect_finite_sel(t, x0v, x1v, y0v, y1v)
        if sel_arg is not None:
            x0v, x1v, y0v, y1v = x0v[sel_arg], x1v[sel_arg], y0v[sel_arg], y1v[sel_arg]

        orientation = str(t.style.get("orientation", "vertical"))
        if orientation == "vertical":
            widths = x1v - x0v
            pos = t.x.values if sel_arg is None else t.x.values[sel_arg]
            value0 = y0v
            value1 = t.y.values if sel_arg is None else t.y.values[sel_arg]
            pos_ref = pw.ship(pos, t.x, scale=self._axis_scale(t.x_axis))
            value1_ref = pw.ship(value1, t.y, scale=self._axis_scale(t.y_axis))
            value0_col = t.y0
            value_axis = "y"
        elif orientation == "horizontal":
            widths = y1v - y0v
            pos = (y0v + y1v) / 2.0
            value0 = x0v
            value1 = x1v
            pos_ref = pw.ship_values(pos, scale=self._axis_scale(t.y_axis))
            value1_ref = pw.ship(value1, t.x1, scale=self._axis_scale(t.x_axis))
            value0_col = t.x0
            value_axis = "x"
        else:
            raise ValueError(f"unknown bar orientation {orientation!r}")

        if len(widths) == 0:
            width = 1.0
        else:
            width = float(widths[0])
            if not np.isfinite(width) or width <= 0 or not np.allclose(widths, width):
                return self._emit_rect(t, pw, (), (), 0)

        style = self._default_styled(t)
        bar_spec: dict[str, Any] = {
            "orientation": orientation,
            "value_axis": value_axis,
            "pos": pos_ref,
            "value1": value1_ref,
            "width": width,
        }
        if len(value0) and np.isfinite(value0).all() and np.all(value0 == value0[0]):
            bar_spec["value0_const"] = float(value0[0])
        else:
            bar_spec["value0"] = pw.ship(
                value0,
                value0_col,
                scale=self._axis_scale(t.y_axis if value_axis == "y" else t.x_axis),
            )

        entry = {
            "id": t.id,
            "kind": t.kind,
            "name": t.name,
            "style": style,
            "tier": "direct",
            "n_points": t.n_points,
            "n_marks": int(len(pos)),
            "x_axis": t.x_axis,
            "y_axis": t.y_axis,
            "bar": bar_spec,
        }
        if t.color_ch is not None:
            entry["color"], _size = self._ship_channels(t, sel_arg, pw.ship_scalar, pw.ship_u8)
        self._ship_trace_styles(entry, t, sel_arg, pw)
        self._ship_row_text(entry, t, sel_arg)
        t.shipped_sel = sel_arg
        t.row_mapping_ready = True
        return self._transition_entry(entry, t, pw, sel_arg)

    @staticmethod
    def _ship_row_text(entry: dict[str, Any], t: Trace, sel) -> None:  # noqa: ANN001
        """Attach per-mark text (tooltip columns, links, accessible names).

        Interaction spec §11. These are short author strings, one per shipped
        mark, so they ride the spec as JSON string arrays — no number ever
        crosses the wire this way (§29). Only direct-tier emitters call this:
        a density grid has no marks to attach them to (§28).
        """

        def shipped(values: list[Optional[str]]) -> list[Optional[str]]:
            if sel is None:
                return list(values)
            return [values[int(i)] for i in sel]

        if t.row_text:
            entry["row_text"] = {name: shipped(values) for name, values in t.row_text.items()}
        if t.hrefs is not None:
            entry["href"] = shipped(t.hrefs)
            entry["href_target"] = t.href_target
        if t.aria_labels is not None:
            entry["aria_label"] = shipped(t.aria_labels)

    def _ship_channels(
        self, t: Trace, sel, ship_scalar, ship_u8, *, quantize_continuous: bool = False
    ) -> tuple[Any, Any]:  # noqa: ANN001
        """Ship a trace's color/size channels (delegates to channels.py — the
        same wire shape serves the build path and drill-in view updates).
        `quantize_continuous` is for live-interaction callers only; the build
        path keeps unit f32 because tooltips denormalize the shipped columns
        (see channels.ship_channels)."""
        return channels.ship_channels(
            t, sel, ship_scalar, ship_u8, quantize_continuous=quantize_continuous
        )

    @staticmethod
    def _ship_trace_styles(entry: dict[str, Any], t: Trace, sel, pw: "_PayloadWriter") -> None:  # noqa: ANN001
        """Attach outline paint and direct instance attributes to a trace spec."""
        if t.stroke_ch is not None:
            entry["stroke"] = channels.ship_color_channel(
                t.stroke_ch, sel, pw.ship_scalar, pw.ship_u8
            )
        if t.style_channels:
            entry["channels"] = channels.ship_style_channels(
                t.style_channels, sel, pw.ship_scalar, pw.ship_u8
            )

    def _density_sample_spec(
        self,
        t: Trace,
        sel: np.ndarray,
        visible: int,
        xr: tuple[float, float],
        yr: tuple[float, float],
        pw: "_PayloadWriter",
        *,
        sample_sel: Optional[np.ndarray] = None,
    ) -> Optional[dict[str, Any]]:
        if visible <= 0:
            return None
        if sample_sel is None:
            categories = None
            if t.color_ch and t.color_ch.mode == "categorical" and t.color_ch.codes is not None:
                categories = t.color_ch.codes[sel]
            sample_sel = lod.sample_rows_for_target(
                sel,
                DENSITY_SAMPLE_TARGET,
                categories=categories,
                seed=DENSITY_SAMPLE_SEED,
            )
        if len(sample_sel) == 0:
            return None
        color_spec, size_spec = self._ship_channels(t, sample_sel, pw.ship_scalar, pw.ship_u8)
        style = dict(t.style)
        try:
            style["opacity"] = min(float(style.get("opacity", 0.8)), 0.55)
        except (TypeError, ValueError):
            style["opacity"] = 0.55
        x_col = pw.ship_values(
            t.x.values[sample_sel], kind=t.x.kind, scale=self._axis_scale(t.x_axis)
        )
        y_col = pw.ship_values(
            t.y.values[sample_sel], kind=t.y.kind, scale=self._axis_scale(t.y_axis)
        )
        sample = {
            "mode": "sampled",
            "n": int(len(sample_sel)),
            "visible": int(visible),
            "target": DENSITY_SAMPLE_TARGET,
            "level": 0,
            "seed": DENSITY_SAMPLE_SEED,
            "x": {"col": x_col, **pw.columns[x_col]},
            "y": {"col": y_col, **pw.columns[y_col]},
            "x_range": list(xr),
            "y_range": list(yr),
            "color": color_spec,
            "size": size_spec,
            "style": style,
        }
        self._ship_trace_styles(sample, t, sample_sel, pw)
        return sample

    def _density_trace_spec(self, t: Trace, xr, yr, w, h, pw: "_PayloadWriter") -> dict[str, Any]:  # noqa: ANN001
        """Bin a scatter into a density grid and build its spec entry (§5 Tier 2).
        The grid ships in the client's one-byte log texture precision; exact
        visible counts remain metadata, and the client recomputes the
        normalization domain per view so brightness is stable (§F6)."""
        # A clean full-domain trace has identity visible rows. Avoid allocating
        # and then hashing an N-entry u32 index vector merely to retain the
        # small sampled overlay; the implicit-range samplers apply the same
        # SplitMix predicates with scratch proportional to the returned rows.
        # Compact categorical codes can be scanned directly in Rust; wider
        # codes retain the general visible-index path.
        categorical = bool(t.color_ch and t.color_ch.mode == "categorical")
        compact_categorical = bool(
            categorical
            and t.color_ch is not None
            and t.color_ch.codes is not None
            and t.color_ch.codes.dtype == np.uint8
        )
        # Density grids are uniform in axis-scale coordinates (§28): on a
        # nonlinear axis the columns and window are transformed before binning
        # so every cell covers the same strip of *screen*. The wire keeps raw
        # `x_range`/`y_range` endpoints; renderers interpolate between their
        # scale coordinates.
        # Rows whose continuous color/size is non-finite are not drawn on any
        # tier (§19): they leave the count grid, the mean-color plane, and the
        # sample overlay here exactly as they leave the direct tier through
        # `_finite_sel`. None on the common all-finite path (cached probe).
        rows = channels.finite_channel_rows(t)
        xs, ys = t.x.values, t.y.values
        if rows is not None:
            xs, ys = xs[rows], ys[rows]
        bx, (bx0, bx1) = self._binning_coords(t.x_axis, xs, xr)
        by, (by0, by1) = self._binning_coords(t.y_axis, ys, yr)
        full_identity = (
            rows is None
            and (not categorical or compact_categorical)
            and not (t.x.zone.null_count or t.y.zone.null_count)
            and t.x.min >= xr[0]
            and t.x.max <= xr[1]
            and t.y.min >= yr[0]
            and t.y.max <= yr[1]
        )
        sample_sel = None
        # Per-row index/sample kernels return u32 row ids, so the point-sample
        # overlay and range-index paths top out at 2³²-1 rows. Past that the
        # density grid itself is still exact (bin_2d counts in size_t), so we
        # ship grid-only and record the overlay omission (§28: no silent caps).
        oversized = int(t.n_points) > _U32_MAX
        if oversized:
            # Same binning space as every other branch (§28: scale
            # coordinates on a nonlinear axis), and `visible` counts the rows
            # that were binned — the finite-channel rows, not the column.
            visible = int(len(xs))
            sel = np.empty(0, dtype=np.uint32)
            sample_sel = None
            grid = kernels.bin_2d(bx, by, bx0, bx1, by0, by1, w, h)
        elif full_identity and not pw.point_overlay:
            # Raster export: no overlay is drawn, so take the plain grid kernel
            # instead of the fused grid+sample variants below. `bin_2d` is the
            # grid half of every one of them, so the counts are identical.
            visible = int(t.n_points)
            sel = np.empty(0, dtype=np.uint32)
            grid = kernels.bin_2d(bx, by, bx0, bx1, by0, by1, w, h)
        elif full_identity:
            visible = int(t.n_points)
            sel = np.empty(0, dtype=np.uint32)
            if compact_categorical:
                assert t.color_ch is not None and t.color_ch.codes is not None
                if t.color_ch.counts is not None:
                    grid, sample_sel = lod.bin_2d_stratified_sample_row_range_for_target(
                        bx,
                        by,
                        t.color_ch.codes,
                        len(t.color_ch.categories or ()),
                        bx0,
                        bx1,
                        by0,
                        by1,
                        w,
                        h,
                        DENSITY_SAMPLE_TARGET,
                        counts=t.color_ch.counts,
                        seed=DENSITY_SAMPLE_SEED,
                    )
                else:
                    # Defensive compatibility for traces assembled outside the
                    # normal resolver; production factorization always emits
                    # counts and takes the fused path.
                    grid = kernels.bin_2d(bx, by, bx0, bx1, by0, by1, w, h)
                    sample_sel = lod.stratified_sample_row_range_for_target(
                        t.color_ch.codes,
                        len(t.color_ch.categories or ()),
                        DENSITY_SAMPLE_TARGET,
                        seed=DENSITY_SAMPLE_SEED,
                    )
            else:
                grid, sample_sel = lod.bin_2d_sample_row_range_for_target(
                    bx,
                    by,
                    bx0,
                    bx1,
                    by0,
                    by1,
                    w,
                    h,
                    DENSITY_SAMPLE_TARGET,
                    seed=DENSITY_SAMPLE_SEED,
                )
        else:
            # Fused single pass: grid (bin_2d semantics) + visible rows
            # (range_indices semantics) without re-reading full columns twice.
            grid, sel = kernels.bin_2d_indices(bx, by, bx0, bx1, by0, by1, w, h)
            if rows is not None:
                # The fused kernel indexed the narrowed arrays; the sample
                # overlay and pick bookkeeping speak canonical rows.
                sel = rows[sel]
            visible = int(len(sel))
        encoded_grid, gmax = kernels.density_log_u8(grid)
        # The density surface wears the data's own colors (LOD doc §2): count
        # is the alpha channel, and per-point color channels aggregate to a
        # per-cell mean shipped as an RGBA plane below. `colormap` stays on
        # the wire only for the client's count-only LUT fallback (hand-built
        # specs); no shipped path colormaps counts.
        cmap = (
            t.color_ch.colormap
            if (t.color_ch and t.color_ch.mode in ("constant", "continuous"))
            else channels.DEFAULT_COLORMAP
        )
        dropped_channels = list(t.per_item_channel_names())
        # Cached full-column resolution (LOD doc §2): the O(N) quantize pass
        # is shared with the pyramid build and every later grid reply. A trace
        # with non-finite channel rows resolves over its finite rows instead,
        # row-aligned with the narrowed `bx`/`by` (uncached, like a legend
        # mask: the cache is full-column by definition).
        bin_colors = (
            interaction.trace_bin_colors(t)
            if rows is None
            else channels.resolve_bin_colors(t.color_ch, rows)
        )
        density = {
            "buf": pw.ship_u8(encoded_grid),
            "w": w,
            "h": h,
            "max": gmax,
            "enc": "log-u8",
            "colormap": cmap,
            "x_range": list(xr),
            "y_range": list(yr),
        }
        if bin_colors is not None:
            # Mean point color per cell, straight-alpha RGBA8: the color the
            # points themselves would downsample to (averaged in linear
            # light). The channel is aggregated, recorded via `color_agg`,
            # and therefore leaves the dropped list.
            rgba_grid = kernels.bin_2d_mean_color(bx, by, bx0, bx1, by0, by1, w, h, **bin_colors)
            density["rgba"] = pw.ship_u8(rgba_grid.reshape(-1))
            density["color_agg"] = "mean"
            dropped_channels.remove("color")
        density["channels_dropped"] = bool(dropped_channels)  # compatibility boolean
        density["dropped_channels"] = dropped_channels  # complete, actionable list (§28)
        if t.color_ch and t.color_ch.mode == "constant" and t.color_ch.constant is not None:
            density["color"] = t.color_ch.constant
        if oversized:
            # §28: exact grid, but the deterministic point overlay is dropped
            # because row ids exceed u32. Recorded so the client/legend can say so.
            density["overlay_omitted"] = "rows_exceed_u32"
        if pw.point_overlay:
            sample = self._density_sample_spec(t, sel, visible, xr, yr, pw, sample_sel=sample_sel)
            if sample is not None:
                density["sample"] = sample
        elif "overlay_omitted" not in density:
            # §28: no representation is dropped silently. `oversized` above may
            # have already recorded the more fundamental u32 reason; that one
            # wins, so only claim the field when nothing else has.
            density["overlay_omitted"] = "static_raster"
        entry = {
            "id": t.id,
            "kind": "scatter",
            "name": t.name,
            "style": dict(t.style),
            "tier": "density",
            "n_points": t.n_points,
            "n_marks": int(w * h),
            "visible": visible,
            "x_axis": t.x_axis,
            "y_axis": t.y_axis,
            "density": density,
        }
        if categorical and t.color_ch is not None:
            # Legend chrome needs the encoding even though the per-point codes
            # aggregate into the mean-color plane: ship the channel spec slim
            # (categories + palette, no per-point `buf`) so category rows
            # exist for density-tier traces — the §10 category-toggle path is
            # unreachable without them, and every client consumer of a color
            # buffer already guards on `buf`. Continuous channels stay
            # deliberately unshipped here: a gradient row would claim
            # color == density.
            color_spec = t.color_ch.spec()
            color_spec["palette"] = channels.categorical_palette(
                t.color_ch.colors, len(t.color_ch.categories or ())
            )
            entry["color"] = color_spec
        return entry
