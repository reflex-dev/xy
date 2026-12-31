"""The Figure: a data-less spec + column handles (§9).

The spec is tiny JSON — trace kinds, styles, axis config, and *references* into
the column store. Data never rides in the spec: encoded f32 columns travel as
one binary blob beside it (§29: no JSON numbers, no re-encoding, parse-shaped
work is forbidden on the client).
"""

from __future__ import annotations

import contextlib
import math
import warnings
from collections.abc import Mapping, Sequence
from contextvars import ContextVar
from os import PathLike
from typing import Any, Optional, TypeAlias, Union

import numpy as np

from . import _annotations, _validate, channels, columns, export, interaction, kernels, styles
from . import marks as _marks
from ._annotations import AnnotationsMixin
from ._payload import PayloadMixin
from ._trace import Trace
from .channels import ColorChannel, SizeChannel
from .columns import Column, ColumnStore, ColumnStoreCheckpoint

# Tier/tuning constants live in config.py (shared with interaction/export/
# _payload); several are re-exported here — this module is their historic
# import path and tests import them from `xy._figure` (F401 kept for
# the re-exports; DIRECT_SOFT_CEILING/DEFAULT_PALETTE are also used below).
from .config import (  # noqa: E402, F401
    DECIMATION_THRESHOLD,
    DEFAULT_PALETTE,
    DENSITY_GRID,
    DENSITY_SAMPLE_SEED,
    DENSITY_SAMPLE_TARGET,
    DIRECT_SOFT_CEILING,
    POLAR_DIRECT_CEILING,
    POLAR_MARK_KINDS,
    PROTOCOL_VERSION,
    SCATTER_DENSITY_THRESHOLD,
    default_palette_color,
)
from .dom import validate_dom_slots

_FigureCheckpoint: TypeAlias = tuple[ColumnStoreCheckpoint, int, dict[str, list[str]], int]

# "selection not passed" sentinel for state_patch_message: None is meaningful
# there (clear the selection), so absence needs its own marker.
_STATE_UNSET: Any = object()

#: Structural-probe mode. While active, a mark whose data channels are all
#: empty validates its *configuration* (enums, bounds, colormaps, range
#: shapes) and contributes no traces, instead of refusing zero rows. This is
#: the core validation seam compile gates build on (the Reflex plan probe:
#: spec/design/reflex-integration.md §3.6 "Kind coverage") — structure is
#: checkable with no data bound, and data-dependent aggregation never runs
#: on invented values. Non-empty data behaves identically in and out of
#: probe mode.
_STRUCTURAL_PROBE: ContextVar[bool] = ContextVar("xy_structural_probe", default=False)


@contextlib.contextmanager
def structural_probe():
    """Build figures in structural-probe mode (see ``_STRUCTURAL_PROBE``)."""
    token = _STRUCTURAL_PROBE.set(True)
    try:
        yield
    finally:
        _STRUCTURAL_PROBE.reset(token)


class Selection:
    """The payload handed to an `on_select` callback. Holds the selected
    row indices per trace and lends convenient access to the underlying data —
    callbacks receive real arrays, never JSON."""

    def __init__(self, figure: "Figure", per_trace: dict[int, np.ndarray]) -> None:
        self._figure = figure
        self.per_trace = per_trace  # {trace_id: np.ndarray[uint32]}

    @property
    def index(self) -> np.ndarray:
        """Concatenated selected indices across all traces (single-trace charts
        are the common case, where this is just that trace's indices)."""
        arrs = list(self.per_trace.values())
        return np.concatenate(arrs) if arrs else np.empty(0, dtype="uint32")

    def __len__(self) -> int:
        return int(sum(len(v) for v in self.per_trace.values()))

    def xy(self, trace_id: int = 0) -> tuple[np.ndarray, np.ndarray]:
        """(x, y) f64 arrays for the selected points of a trace (from canonical)."""
        t = interaction._trace(self._figure, trace_id)
        idx = self.per_trace.get(t.id)
        if idx is None:
            return np.empty(0), np.empty(0)
        return t.x.values[idx], t.y.values[idx]

    def rows(self, limit: int | None = None) -> list[dict[str, Any]]:
        """Return deterministic JSON rows based on canonical indices.

        Traces and their indices are ordered ascending. ``limit`` bounds the
        projection without changing the complete selection held by this object.
        """
        rows, _ = interaction.selection_rows(self._figure, self.per_trace, limit)
        return rows


class Figure(AnnotationsMixin, PayloadMixin):
    """Build with `line()` / `scatter()`, display with `show()` (notebook) or
    `to_html()` (standalone file, no kernel round-trips)."""

    def __init__(
        self,
        *,
        width: "int | str" = 900,
        height: "int | str" = 420,
        title: Optional[str] = None,
        x_label: Optional[str] = None,
        y_label: Optional[str] = None,
        padding: Any = None,
        coords: str = "cartesian",
    ) -> None:
        # width/height: pixels, or "100%" to fill the parent container — the
        # client measures the container and re-renders on resize
        # (ResizeObserver), re-requesting decimation/density at the new pixel
        # size (§28). height="100%" needs a parent with a defined height (the
        # usual CSS contract); otherwise the chart falls back to its 120px
        # min-height.
        # Captured at construction so every mark applied to this figure agrees
        # on the mode regardless of where the applier call happens.
        self._structural_probe = _STRUCTURAL_PROBE.get()
        self.width = self._pixel_dimension(width, "width")
        self.height = self._pixel_dimension(height, "height")
        # padding: override the auto plot margins (top, right, bottom, left) in
        # px — a scalar sets all four. None keeps the label-aware defaults. Zero
        # padding + hidden axes gives an edge-to-edge sparkline for dashboards.
        self.padding = self._padding(padding, "padding")
        self.title = self._optional_text(title, "title")
        # Optional renderer-owned title slots. Declarative charts keep using
        # ``title``; the pyplot shim fills this with Matplotlib's independent
        # left/center/right title artists.
        self.title_options: list[dict[str, Any]] = []
        self.x_label = self._optional_text(x_label, "x_label")
        self.y_label = self._optional_text(y_label, "y_label")
        # "cartesian" (two separable axes) or "polar" (the x axis carries theta,
        # the y axis carries r). Polar reinterprets the same two axes rather
        # than declaring new ids: axis ids are required to start with 'x'/'y' in
        # four separate places, and the interaction axis policies are built on
        # that grammar. See spec/design/polar-axes.md.
        self.coords = _validate.coords(coords, "coords")
        self.axis_options: dict[str, dict[str, Any]] = {
            "x": {"label": self.x_label, "side": "bottom"},
            "y": {"label": self.y_label, "side": "left"},
        }
        self.store = ColumnStore()
        self.traces: list[Trace] = []
        self.show_legend = True
        self.legend_options: dict[str, Any] = {}
        # Additional legend boxes (each with its own explicit items + loc),
        # e.g. the pyplot shim's manually added Legend artists. Empty for the
        # ordinary single-legend case.
        self.extra_legends: list[dict[str, Any]] = []
        # None keeps the declarative engine's two-axis baseline convention;
        # pyplot sets an explicit Matplotlib-style spine list.
        self.frame_sides: Optional[list[str]] = None
        self.colorbar_options: Optional[dict[str, Any]] = None
        # Declarative export defaults (xy.export_config): governs the client
        # modebar's format menu + filename and the Python export defaults.
        self.export_options: Optional[dict[str, Any]] = None
        self.show_modebar = True
        self.show_tooltip = True
        self.class_name: Optional[str] = None
        self.class_names: dict[str, str] = {}
        self.style: dict[str, str | int | float] = {}
        self.chrome_styles: dict[str, dict[str, str | int | float]] = {}
        self.tooltip: Optional[dict[str, Any]] = None
        self.interaction: dict[str, Any] = {}
        # Browser-only motion policy. Static/native exporters intentionally
        # ignore this and always render the deterministic final scene.
        self.animation_options: Optional[dict[str, Any]] = None
        self.mark_style: dict[str, dict[str, str | int | float]] = {}
        # Categorical color cycle for this chart: unnamed series colors AND
        # categorical color channels. `xy.theme(palette=[...])` replaces it;
        # None means the built-in CVD-safe default (config.DEFAULT_PALETTE).
        # Set before any mark is applied — a trace bakes its color at build.
        # A list is a positional cycle; a `{category: color}` mapping pins
        # colors to category labels (`palette_cycle` flattens it for the
        # series cycle, `channels.resolve_color` looks categories up in it).
        self.palette: Union[list[str], dict[str, str], None] = None
        # How many logical series have already taken a palette slot. The cycle
        # advances per *series*, never per trace: a box is four traces and a
        # stem is two, and indexing by `len(self.traces)` made those marks skip
        # (or collide on) palette entries — four brand colors and four boxes
        # painted every box `palette[0]`.
        self._series_cursor = 0
        self.annotations: list[dict[str, Any]] = []
        self._axis_categories: dict[str, list[str]] = {}
        # Declarative marks still call the shared fluent mark bodies with the
        # channel dimensions ("x"/"y").  Chart temporarily points those
        # dimensions at the mark's bound axis ids while it applies each mark,
        # so category registries stay independent for x, x2, y, y2, ... .
        self._active_axis_ids: dict[str, str] = {"x": "x", "y": "y"}
        self._widget: Any = None
        # Kernel-side durable view-state cache (spec/design/view-state.md
        # §5.1): the browser client owns the live state; this mirror is fed
        # by the view/selection events the transports already deliver, so
        # `view_state()` never round-trips. Reads are eventually consistent.
        self._view_state_ranges: Optional[dict[str, list[float]]] = None
        self._view_state_selection: Optional[dict[str, Any]] = None
        # Monotonic streaming-append counter; rides the spec as
        # `append.seq` so trait-transported hosts can detect the refresh
        # (wire-protocol §4).
        self._append_seq = 0

    # -- palette ------------------------------------------------------------

    @property
    def palette_cycle(self) -> Optional[list[str]]:
        """The chart palette as a positional cycle, or None when unset.

        A `{category: color}` palette pins colors by label; series that are not
        categories still need an order, and the mapping's own is the only one
        the author expressed."""
        if self.palette is None:
            return None
        if isinstance(self.palette, dict):
            return list(self.palette.values())
        return list(self.palette)

    @property
    def colors(self) -> list[str]:
        """This chart's categorical cycle — its own palette, else the default."""
        return self.palette_cycle or list(DEFAULT_PALETTE)

    def palette_color(self, index: int, *, stacklevel: int = 3) -> str:
        """Color for the `index`-th series (0-based): the chart palette, cycled.

        Wrapping is allowed but never silent (§28) — see
        `config.default_palette_color`, which owns the built-in-palette warning
        and its CVD-order rationale."""
        cycle = self.palette_cycle
        if cycle is None:
            return default_palette_color(index, stacklevel=stacklevel + 1)
        if index >= len(cycle):
            warnings.warn(
                f"more than {len(cycle)} series use default colors; the chart "
                f"palette repeats every {len(cycle)} (series "
                f"{len(cycle) + 1} wears series 1's color). Pass a longer "
                "xy.theme(palette=...), or an explicit color= per series.",
                RuntimeWarning,
                stacklevel=stacklevel,
            )
        return cycle[index % len(cycle)]

    def next_series_color(self, *, stacklevel: int = 4) -> str:
        """Take the next categorical slot for one logical series.

        Marks call this only when the caller gave no `color=`, so a mark that
        builds several traces (box, stem) — or that delegates to another mark
        body with the color already resolved — consumes exactly one slot."""
        index = self._series_cursor
        self._series_cursor += 1
        return self.palette_color(index, stacklevel=stacklevel)

    # -- axis config --------------------------------------------------------

    def set_axis(
        self,
        axis_id: str,
        *,
        label: Optional[str] = None,
        label_position: Optional[Any] = None,
        label_offset: Optional[float] = None,
        label_angle: Optional[float] = None,
        type_: Optional[str] = None,
        constant: Optional[float] = None,
        domain: Optional[tuple[float, float]] = None,
        margin: Optional[float] = None,
        bounds: Any = None,
        reverse: bool = False,
        format: Optional[str] = None,
        tick_count: Optional[int] = None,
        tick_values: Optional[Any] = None,
        minor_tick_values: Optional[Any] = None,
        tick_labels: Optional[Any] = None,
        tick_label_angle: Optional[float] = None,
        tick_label_strategy: Optional[str] = None,
        tick_label_anchor: Optional[str] = None,
        tick_label_min_gap: Optional[float] = None,
        side: Optional[str] = None,
        tick_sides: Optional[Any] = None,
        tick_label_sides: Optional[Any] = None,
        style: Optional[dict[str, Any]] = None,
        minor_style: Optional[dict[str, Any]] = None,
        nonpositive: Optional[str] = None,
        theta_unit: Optional[str] = None,
        theta_zero: Optional[Any] = None,
        theta_direction: Optional[str] = None,
        sector: Optional[tuple[float, float]] = None,
        grid_shape: Optional[str] = None,
        hole: Optional[float] = None,
        r_origin: Optional[float] = None,
    ) -> "Figure":
        axis_id = self._axis_id(axis_id, "axis id")
        axis_dim = self._axis_dim(axis_id)
        if type_ is not None and type_ not in {"linear", "time", "log", "symlog"}:
            raise ValueError("axis type_ must be one of None, 'linear', 'time', 'log', or 'symlog'")
        if constant is not None:
            constant = self._finite_scalar(constant, f"{axis_id} axis constant")
            if constant <= 0:
                raise ValueError(f"{axis_id} axis constant must be positive")
            if type_ != "symlog":
                raise ValueError(f"{axis_id} axis constant is only valid for a symlog axis")
        if domain is not None:
            domain = self._finite_increasing_pair(domain, f"{axis_id} axis domain")
            if type_ == "log" and domain[0] <= 0:
                raise ValueError(f"{axis_id} log axis domain must be positive")
        if margin is not None:
            margin = self._nonnegative_scalar(margin, f"{axis_id} axis margin")
        if isinstance(bounds, str):
            if bounds != "data":
                raise ValueError(f"{axis_id} axis bounds must be an increasing pair or 'data'")
        elif bounds is not None:
            bounds = self._finite_increasing_pair(bounds, f"{axis_id} axis bounds")
            if type_ == "log" and bounds[0] <= 0:
                raise ValueError(f"{axis_id} log axis bounds must be positive")
        if theta_unit is not None:
            theta_unit = _validate.theta_unit(theta_unit, f"{axis_id} axis theta_unit")
        if theta_direction is not None:
            theta_direction = _validate.theta_direction(
                theta_direction, f"{axis_id} axis theta_direction"
            )
        if theta_zero is not None:
            theta_zero = _validate.theta_zero(theta_zero, f"{axis_id} axis theta_zero")
        if sector is not None:
            sector = _validate.theta_sector(sector, f"{axis_id} axis sector")
        if grid_shape is not None:
            grid_shape = _validate.polar_grid_shape(grid_shape, f"{axis_id} axis grid_shape")
        if hole is not None:
            hole = _validate.polar_hole(hole, f"{axis_id} axis hole")
        if r_origin is not None:
            r_origin = self._finite_scalar(r_origin, f"{axis_id} axis r_origin")
        if hole is not None and r_origin is not None:
            raise ValueError(f"{axis_id} axis hole and r_origin are mutually exclusive")
        if axis_dim == "y" and any(
            option is not None
            for option in (theta_unit, theta_direction, theta_zero, sector, grid_shape)
        ):
            raise ValueError(
                f"{axis_id} axis: theta options describe the angular "
                "axis and belong on an x axis (xy.theta_axis); the radial axis is the y axis"
            )
        if axis_dim == "x" and any(option is not None for option in (hole, r_origin)):
            raise ValueError(
                f"{axis_id} axis: hole/r_origin describe the radial axis and belong on a "
                "y axis (xy.r_axis); the angular axis is the x axis"
            )
        if type_ == "log" and r_origin is not None and r_origin <= 0:
            raise ValueError(f"{axis_id} log axis r_origin must be positive")
        if sector is not None and self.coords == "polar":
            unit = theta_unit or "radians"
            turn = 360.0 if unit == "degrees" else 2.0 * math.pi
            if sector[1] - sector[0] > turn:
                raise ValueError(
                    f"{axis_id} axis sector sweep must not exceed one full turn ({turn:g} {unit})"
                )
        if side is None:
            side = "bottom" if axis_dim == "x" else ("right" if axis_id != "y" else "left")
        elif axis_dim == "x" and side not in {"top", "bottom"}:
            raise ValueError("x axis side must be 'top' or 'bottom'")
        elif axis_dim == "y" and side not in {"left", "right"}:
            raise ValueError("y axis side must be 'left' or 'right'")
        if tick_sides is not None:
            if isinstance(tick_sides, (str, bytes)) or not isinstance(tick_sides, Sequence):
                raise ValueError(f"{axis_id} axis tick_sides must be a sequence")
            allowed_tick_sides = ("bottom", "top") if axis_dim == "x" else ("left", "right")
            tick_sides = list(tick_sides)
            if any(value not in allowed_tick_sides for value in tick_sides):
                raise ValueError(
                    f"{axis_id} axis tick_sides must contain only {list(allowed_tick_sides)}"
                )
            tick_sides = [value for value in allowed_tick_sides if value in tick_sides]
        if tick_label_sides is not None:
            if isinstance(tick_label_sides, (str, bytes)) or not isinstance(
                tick_label_sides, Sequence
            ):
                raise ValueError(f"{axis_id} axis tick_label_sides must be a sequence")
            allowed_label_sides = ("bottom", "top") if axis_dim == "x" else ("left", "right")
            tick_label_sides = list(tick_label_sides)
            if any(value not in allowed_label_sides for value in tick_label_sides):
                raise ValueError(
                    f"{axis_id} axis tick_label_sides must contain only {list(allowed_label_sides)}"
                )
            tick_label_sides = [value for value in allowed_label_sides if value in tick_label_sides]
        values = (
            None
            if tick_values is None
            else [self._finite_scalar(value, f"{axis_id} tick value") for value in tick_values]
        )
        minor_values = (
            None
            if minor_tick_values is None
            else [
                self._finite_scalar(value, f"{axis_id} minor tick value")
                for value in minor_tick_values
            ]
        )
        if nonpositive is not None and (type_ != "log" or nonpositive not in {"clip", "mask"}):
            raise ValueError(f"{axis_id} axis nonpositive must be 'clip' or 'mask' on a log axis")
        labels = None if tick_labels is None else [str(value) for value in tick_labels]
        if labels is not None and (values is None or len(labels) != len(values)):
            raise ValueError(f"{axis_id} tick_labels must match tick_values")
        self.axis_options[axis_id] = {
            "label": self._optional_text(label, f"{axis_id} axis label"),
            "label_position": self._axis_label_position(
                label_position, f"{axis_id} axis label_position"
            ),
            "label_offset": self._optional_finite_scalar(
                label_offset, f"{axis_id} axis label_offset"
            ),
            "label_angle": self._optional_finite_scalar(label_angle, f"{axis_id} axis label_angle"),
            "type": type_,
            "constant": constant,
            "domain": domain,
            "margin": margin,
            "bounds": bounds,
            "reverse": self._bool_param(reverse, f"{axis_id} axis reverse"),
            "format": self._optional_text(format, f"{axis_id} axis format"),
            "tick_count": self._optional_positive_int(tick_count, f"{axis_id} axis tick_count"),
            "tick_values": values,
            "minor_tick_values": minor_values,
            "tick_labels": labels,
            "tick_label_angle": self._optional_finite_scalar(
                tick_label_angle, f"{axis_id} axis tick_label_angle"
            ),
            "tick_label_strategy": self._axis_tick_label_strategy(
                tick_label_strategy, f"{axis_id} axis tick_label_strategy"
            ),
            "tick_label_anchor": self._axis_tick_label_anchor(
                tick_label_anchor, f"{axis_id} axis tick_label_anchor"
            ),
            "tick_label_min_gap": None
            if tick_label_min_gap is None
            else self._nonnegative_scalar(tick_label_min_gap, f"{axis_id} axis tick_label_min_gap"),
            "side": side,
            "tick_sides": tick_sides,
            "tick_label_sides": tick_label_sides,
            "style": styles.compile_axis_style(style, f"{axis_id} axis style"),
            "minor_style": styles.compile_axis_style(minor_style, f"{axis_id} minor axis style"),
            "nonpositive": nonpositive,
            # Polar angular configuration. Meaningless on a cartesian chart and
            # omitted from the wire there, so existing specs stay byte-identical.
            "theta_unit": theta_unit,
            "theta_zero": theta_zero,
            "theta_direction": theta_direction,
            "sector": sector,
            "grid_shape": grid_shape,
            "hole": hole,
            "r_origin": r_origin,
        }
        if axis_id == "x":
            self.x_label = self.axis_options[axis_id]["label"]
        elif axis_id == "y":
            self.y_label = self.axis_options[axis_id]["label"]
        return self

    def _set_axis_domain(self, axis_id: str, domain: tuple[float, float]) -> "Figure":
        """Update only an axis domain, preserving every other configured option.

        Facet domain sharing must not reset `type_`/`label`/`reverse`/`format`/
        tick options the way a full `set_axis` replay from defaults would.
        """
        axis_id = self._axis_id(axis_id, "axis id")
        opts = self.axis_options.setdefault(axis_id, {})
        domain = self._finite_increasing_pair(domain, f"{axis_id} axis domain")
        if opts.get("type") == "log" and domain[0] <= 0:
            raise ValueError(f"{axis_id} log axis domain must be positive")
        opts["domain"] = domain
        return self

    def set_interaction(
        self,
        *,
        hover: Optional[bool] = None,
        click: Optional[bool] = None,
        select: Optional[bool] = None,
        brush: Optional[bool] = None,
        crosshair: Optional[bool] = None,
        navigation: Optional[bool] = None,
        pan: Optional[bool] = None,
        pan_axes: Optional[tuple[str, ...]] = None,
        zoom: Optional[bool] = None,
        default_drag_action: Optional[str] = None,
        zoom_axes: Optional[tuple[str, ...]] = None,
        zoom_limits: Any = None,
        wheel_zoom: Optional[bool] = None,
        box_zoom: Optional[bool] = None,
        zoom_buttons: Optional[bool] = None,
        double_click_reset: Optional[bool] = None,
        reset_axes: Optional[tuple[str, ...]] = None,
        link_group: Optional[str] = None,
        link_axes: Optional[tuple[str, ...]] = None,
        link_select: Optional[bool] = None,
        history: Optional[bool] = None,
    ) -> "Figure":
        updates: dict[str, Any] = {}
        for name, value in (
            ("hover", hover),
            ("click", click),
            ("select", select),
            ("brush", brush),
            ("crosshair", crosshair),
            ("navigation", navigation),
            ("pan", pan),
            ("zoom", zoom),
            ("wheel_zoom", wheel_zoom),
            ("box_zoom", box_zoom),
            ("zoom_buttons", zoom_buttons),
            ("double_click_reset", double_click_reset),
            ("link_select", link_select),
            ("history", history),
        ):
            normalized = self._optional_bool(value, f"interaction {name}")
            if normalized is not None:
                updates[name] = normalized
        for name, axes in (
            ("pan_axes", pan_axes),
            ("zoom_axes", zoom_axes),
            ("reset_axes", reset_axes),
        ):
            if axes is not None:
                updates[name] = self._axis_policy(axes, name)
        if zoom_limits is not None:
            updates["zoom_limits"] = zoom_limits
        if default_drag_action is not None:
            updates["default_drag_action"] = self._default_drag_action(default_drag_action)
        if link_group is not None:
            group = self._optional_text(link_group, "interaction link_group")
            if not group:
                raise ValueError("interaction link_group must be a non-empty string or None")
            updates["link_group"] = group
        if link_axes is not None:
            updates["link_axes"] = self._axis_policy(link_axes, "link_axes")
        self.interaction.update(updates)
        return self

    def set_mark_style(
        self,
        *,
        hover: Optional[dict[str, Any]] = None,
        selected: Optional[dict[str, Any]] = None,
        unselected: Optional[dict[str, Any]] = None,
    ) -> "Figure":
        """Configure legacy standalone hover/selection styling.

        This low-level compatibility hook is intentionally not exposed by the
        declarative component API. Reflex integrations should derive ordinary
        mark props/styles from Reflex state instead of maintaining XY state.
        """
        for state, value in (
            ("hover", hover),
            ("selected", selected),
            ("unselected", unselected),
        ):
            style = self._optional_state_style(value, f"mark_style {state}")
            if style:
                self.mark_style[state] = {**self.mark_style.get(state, {}), **style}
        return self

    # -- trace builders -----------------------------------------------------

    def _ingest_xy(self, x: Any, y: Any, kind: str) -> tuple[Column, Column]:
        """Ingest an (x, y) pair into the column store with the equal-length
        contract every xy chart shares (line/scatter/area/bar/…)."""
        checkpoint = self.store.checkpoint()
        try:
            try:
                xc, yc = self.store.ingest_pair(x, y)
            except ValueError as error:
                if str(error).startswith("x and y must have equal length"):
                    raise ValueError(f"{kind} {error}") from error
                raise
            return xc, yc
        except Exception:
            self.store.rollback(checkpoint)
            raise

    def _checkpoint(self) -> _FigureCheckpoint:
        return (
            self.store.checkpoint(),
            len(self.traces),
            {axis: list(labels) for axis, labels in self._axis_categories.items()},
            len(self.annotations),
        )

    def _rollback(self, checkpoint: _FigureCheckpoint) -> None:
        store_checkpoint, trace_len, axis_categories, annotation_len = checkpoint
        self.store.rollback(store_checkpoint)
        del self.traces[trace_len:]
        del self.annotations[annotation_len:]
        self._axis_categories = axis_categories

    # The mark implementations live in the declarative core (marks.py); they
    # are bound here as the fluent methods, so `Figure.scatter is marks.scatter`
    # — one body, one signature, one set of defaults for both dialects.
    line = _marks.line
    area = _marks.area
    scatter = _marks.scatter
    histogram = _marks.histogram
    hist = _marks.hist
    error_band = _marks.error_band
    errorbar = _marks.errorbar
    box = _marks.box
    violin = _marks.violin
    ecdf = _marks.ecdf
    hexbin = _marks.hexbin
    contour = _marks.contour
    step = _marks.step
    stairs = _marks.stairs
    stem = _marks.stem
    segments = _marks.segments
    links = _marks.links
    ribbon = _marks.ribbon
    sankey = _marks.sankey
    funnel = _marks.funnel
    triangle_mesh = _marks.triangle_mesh
    bar = _marks.bar
    column = _marks.column
    heatmap = _marks.heatmap

    def _append_segment_trace(self, *args: Any, **kwargs: Any) -> None:
        _marks._append_segment_trace(self, *args, **kwargs)

    def _rect_mark_style(
        self,
        kind: str,
        corner_radius: Any,
        stroke: Optional[str],
        stroke_width: float,
        fill: Any,
        wedge_gap: float = 0.0,
    ) -> dict[str, Any]:
        """Validate the rect-family mark styling (rounded corners, border,
        gradient fill) into the sparse style keys the client renders.

        `corner_radius` is a px float for all four corners, or a `(tip, base)`
        pair in mark space — `(6, 0)` rounds only the value end of each bar
        (the top of a vertical bar), which stays correct for horizontal and
        negative bars. Setting `stroke` alone implies a 1px border, matching
        CSS expectations; the client defaults a widthed border with no color
        to the mark color."""
        style: dict[str, Any] = {}
        if isinstance(corner_radius, (tuple, list)):
            if len(corner_radius) != 2:
                raise ValueError(f"{kind} corner_radius pair must be (tip, base)")
            tip = self._nonnegative_scalar(corner_radius[0], f"{kind} corner_radius tip")
            base = self._nonnegative_scalar(corner_radius[1], f"{kind} corner_radius base")
            if tip or base:
                style["corner_radius"] = [tip, base]
        else:
            radius = self._nonnegative_scalar(corner_radius, f"{kind} corner_radius")
            if radius:
                style["corner_radius"] = radius
        gap = self._nonnegative_scalar(wedge_gap, f"{kind} wedge_gap")
        if gap:
            # Gap between neighbouring polar wedges, in PX — an angular pad's
            # gap is `r · dtheta` wide and so tapers to nothing at the hole.
            # Meaningless under cartesian coords, where bars have their own
            # width; recorded on the style and read only by the wedge paths.
            style["wedge_gap"] = gap
        stroke = self._optional_css_color(stroke, f"{kind} stroke")
        stroke_width = self._nonnegative_scalar(stroke_width, f"{kind} stroke_width")
        stroke_width = _marks._implied_stroke_width(stroke, stroke_width)
        fill_spec = _validate.mark_fill(fill, f"{kind} fill")
        if stroke is not None:
            style["stroke"] = stroke
        if stroke_width:
            style["stroke_width"] = stroke_width
        if fill_spec is not None:
            style["fill"] = fill_spec
        return style

    def _append_bar_rect(
        self,
        kind: str,
        orientation: str,
        pos0: np.ndarray,
        pos1: np.ndarray,
        value0: np.ndarray,
        value1: np.ndarray,
        *,
        name: Optional[str],
        color: Optional[str],
        opacity: float,
        role: str,
        extra_style: Optional[dict[str, Any]] = None,
        color_ch: Optional[ColorChannel] = None,
        stroke_ch: Optional[ColorChannel] = None,
        style_channels: Optional[dict[str, Any]] = None,
    ) -> None:
        if orientation == "vertical":
            self._append_rect_trace(
                kind,
                pos0,
                pos1,
                value0,
                value1,
                name=name,
                color=color,
                opacity=opacity,
                role=role,
                orientation=orientation,
                extra_style=extra_style,
                color_ch=color_ch,
                stroke_ch=stroke_ch,
                style_channels=style_channels,
            )
        else:
            self._append_rect_trace(
                kind,
                value0,
                value1,
                pos0,
                pos1,
                name=name,
                color=color,
                opacity=opacity,
                role=role,
                orientation=orientation,
                extra_style=extra_style,
                color_ch=color_ch,
                stroke_ch=stroke_ch,
                style_channels=style_channels,
            )

    @staticmethod
    def _as_1d_float(values: Any, label: str) -> np.ndarray:
        if hasattr(values, "to_numpy"):
            values = values.to_numpy()
        arr = np.asarray(values)
        if arr.ndim != 1:
            raise ValueError(f"{label} must be 1-D, got shape {arr.shape}")
        return Figure._real_float_array(arr, label)

    # Shared argument validators (bodies live in `_validate`); these thin
    # staticmethod aliases keep `self._foo(...)` call sites — and the two
    # helpers `components` reaches through `Figure` — unchanged.
    _finite_scalar = staticmethod(_validate.finite_scalar)
    _finite_increasing_pair = staticmethod(_validate.finite_increasing_pair)
    _positive_scalar = staticmethod(_validate.positive_scalar)
    _optional_finite_scalar = staticmethod(_validate.optional_finite_scalar)
    _optional_positive_int = staticmethod(_validate.optional_positive_int)
    _axis_tick_label_strategy = staticmethod(_validate.axis_tick_label_strategy)
    _axis_tick_label_anchor = staticmethod(_validate.axis_tick_label_anchor)
    _nonnegative_scalar = staticmethod(_validate.nonnegative_scalar)
    _opacity = staticmethod(_validate.opacity)
    _padding = staticmethod(_validate.plot_padding)
    _optional_bool = staticmethod(_validate.optional_bool)
    _bool_param = staticmethod(_validate.bool_param)
    _axis_id = staticmethod(_validate.axis_id)
    _optional_text = staticmethod(_validate.optional_text)
    _optional_css_color = staticmethod(_validate.optional_css_color)
    _string_mapping = staticmethod(_validate.string_mapping)
    _style_mapping = staticmethod(_validate.style_mapping)

    @staticmethod
    def _axis_dim(axis_id: str) -> str:
        return "x" if axis_id.startswith("x") else "y"

    def _axis_policy(self, value: Any, name: str) -> list[str]:
        if not isinstance(value, (tuple, list)):
            raise ValueError(f"interaction {name} must be a tuple/list of declared axis IDs")
        axes = list(value)
        if not axes:
            raise ValueError(f"interaction {name} must contain at least one axis")
        unknown = [axis for axis in axes if axis not in self.axis_options]
        if unknown:
            raise ValueError(
                f"interaction {name} contains unknown axis IDs {unknown!r}; "
                f"declared axes are {list(self.axis_options)!r}"
            )
        out: list[str] = []
        for axis in axes:
            if axis not in out:
                out.append(axis)
        return out

    @staticmethod
    def _default_drag_action(value: Any) -> str:
        allowed = {
            "auto",
            "none",
            "pan",
            "zoom",
            "select",
            "select-x",
            "select-y",
            "select-lasso",
        }
        if not isinstance(value, str) or value not in allowed:
            choices = ", ".join(repr(mode) for mode in sorted(allowed))
            raise ValueError(f"interaction default_drag_action must be one of {choices}")
        return value

    @staticmethod
    def _zoom_limit_pair(value: Any, label: str) -> list[Optional[float]]:
        if not isinstance(value, (tuple, list)) or len(value) != 2:
            raise ValueError(f"{label} must be a two-item tuple/list")
        normalized: list[Optional[float]] = []
        for endpoint in value:
            if endpoint is None:
                normalized.append(None)
                continue
            if isinstance(endpoint, (bool, np.bool_)):
                raise ValueError(f"{label} endpoints must be positive finite numbers or None")
            try:
                number = float(endpoint)
            except (TypeError, ValueError) as exc:
                raise ValueError(
                    f"{label} endpoints must be positive finite numbers or None"
                ) from exc
            if not np.isfinite(number) or number <= 0:
                raise ValueError(f"{label} endpoints must be positive finite numbers or None")
            normalized.append(number)
        lower, upper = normalized
        if lower is not None and upper is not None and lower > upper:
            raise ValueError(f"{label} lower endpoint must not exceed its upper endpoint")
        if (lower is not None and lower > 1.0) or (upper is not None and upper < 1.0):
            raise ValueError(f"{label} must contain home magnification 1.0")
        return normalized

    def _zoom_limits(self, value: Any) -> dict[str, list[Optional[float]]]:
        selected = self._interaction_axes("zoom_axes")
        default = [1.0, None]
        if isinstance(value, Mapping):
            unknown = [axis for axis in value if axis not in self.axis_options]
            if unknown:
                raise ValueError(f"interaction zoom_limits contains unknown axis IDs {unknown!r}")
            normalized = {axis: list(default) for axis in selected}
            for axis in self.axis_options:
                if axis in value:
                    normalized[axis] = self._zoom_limit_pair(
                        value[axis], f"interaction zoom_limits[{axis!r}]"
                    )
            return normalized
        pair = self._zoom_limit_pair(value, "interaction zoom_limits")
        return {axis: list(pair) for axis in selected}

    def _interaction_axes(self, name: str) -> list[str]:
        value = self.interaction.get(name)
        return list(self.axis_options) if value is None else self._axis_policy(value, name)

    def _validate_funnel_axes(self) -> None:
        """Refuse axis types the funnel geometry cannot draw truthfully.

        A funnel's segments are centered on zero, so half its corners are
        negative — a log cross axis maps them to NaN and a symlog one bends
        the silhouette; a time cross axis has no meaning for widths. The
        stage axis is categorical by construction, and a forced type
        (`_axis_kind` lets a forced "time" beat the category registry) would
        silently strip the stage labels. Every one of these *would* draw
        something, and a plausible wrong picture is worse than an error (§28).
        """
        for t in self.traces:
            if t.kind != "funnel":
                continue
            vertical = str(t.style.get("orientation", "vertical")) == "vertical"
            cross_axis = t.x_axis if vertical else t.y_axis
            stage_axis = t.y_axis if vertical else t.x_axis
            cross_type = self.axis_options.get(cross_axis, {}).get("type")
            if cross_type in {"log", "symlog", "time"}:
                raise ValueError(
                    f"funnel cross axis {cross_axis!r} cannot be {cross_type!r}: "
                    "segments are centered on zero, so their widths only read "
                    "on a linear axis"
                )
            stage_type = self.axis_options.get(stage_axis, {}).get("type")
            if stage_type in {"log", "symlog", "time"}:
                raise ValueError(
                    f"funnel stage axis {stage_axis!r} cannot be {stage_type!r}: "
                    "the stage axis is categorical (stage names in declared order)"
                )

    def _validate_coords(self) -> None:
        """Refuse mark kinds the polar transform does not yet render correctly.

        A whole-scene check rather than a per-mark one: marks can be appended
        at any time, so only payload-build time sees the finished figure.

        The refusal is deliberate. Every unsupported kind here *would* draw
        something — a bar would come out as a chord-edged rectangle rather than
        an annular sector, an area would fill the wrong region — and a
        plausible wrong picture is worse than an error. §28 requires the
        decision to ship rather than be silently approximated.
        """
        if self.coords != "polar":
            return
        unsupported = sorted({t.kind for t in self.traces} - POLAR_MARK_KINDS)
        if unsupported:
            raise ValueError(
                f"coords='polar' does not support {unsupported} yet; "
                f"supported kinds are {sorted(POLAR_MARK_KINDS)}. "
                "See spec/design/polar-axes.md."
            )
        unsupported_annotations = sorted(
            {str(annotation.get("kind")) for annotation in self.annotations} & {"rule", "band"}
        )
        if unsupported_annotations:
            raise ValueError(
                "coords='polar' does not support rule/band annotations yet; "
                f"found {unsupported_annotations}. Point-anchored text, label, marker, "
                "arrow, and callout annotations remain supported."
            )
        # One angular and one radial axis, no more. A secondary axis binds and
        # validates exactly like a Cartesian one, but the polar transform reads
        # only the primary pair, so the result is the failure this method exists
        # to prevent: an overlapping secondary range draws *pixel-identical* to
        # the primary, inviting the reader to decode it against a tick ladder it
        # does not belong to, while a disjoint one culls the series away
        # entirely — and either way the axis still gets its Cartesian spine and
        # title drawn in the gutter of a disc. Refuse instead.
        extra_axes = sorted(
            (
                set(self.axis_options)
                | {t.x_axis for t in self.traces}
                | {t.y_axis for t in self.traces}
            )
            - {"x", "y"}
        )
        if extra_axes:
            raise ValueError(
                "coords='polar' supports a single angular ('x') and radial ('y') "
                f"axis; found {extra_axes}. See spec/design/polar-axes.md."
            )
        theta = self.axis_options.get("x", {})
        # A non-linear *angle* has no coherent projection, and the two renderers
        # never agreed on one: the client scales theta before projecting it
        # while the static exporters ignore the scale outright (their SVG is
        # byte-identical across linear/log/symlog), so the same figure points a
        # datum at opposite sides of the disc depending on where it is drawn.
        # The spec offers a scale row for r only; a log radial axis stays valid.
        # Inspecting only the *declared* spelling let an inferred time column
        # through: datetime theta shipped with kind="time" pinned to a fixed
        # 0..2pi range, so twelve consecutive days wrapped the disc billions of
        # times and the spokes were labelled as radians. `theta_axis(domain=)`
        # is aliased to `sector`, so there was no escape hatch either. Refuse on
        # the resolved kind, and say what a time angle would have to mean.
        if self._axis_kind("x") == "time":
            raise ValueError(
                "coords='polar' does not support a time angular axis; an "
                "instant has no angle. Map time onto the turn yourself — e.g. "
                "theta = 2*pi * ((t - t0) / period) — and pass the result as a "
                "number. A time *radial* axis (r_axis) is supported."
            )
        theta_scale = theta.get("type")
        if theta_scale is not None and theta_scale != "linear":
            raise ValueError(
                f"coords='polar' does not support a {theta_scale!r} angular axis; "
                "the angle must be linear. A log or symlog *radial* axis "
                "(r_axis) is supported. See spec/design/polar-axes.md."
            )
        # `reverse` is the Cartesian "flip this axis" switch; on a disc the
        # equivalent is a direction of travel, which the angular axis already
        # spells as `direction`. It rode the wire as `"reverse": true` and every
        # renderer ignored it, so the axis silently drew unreversed — the same
        # accepted-but-inert trap as a secondary axis. Point at the switch that
        # works instead. (`r_axis(reverse=True)` is honoured and unaffected.)
        if theta.get("reverse"):
            raise ValueError(
                "coords='polar' does not support reverse=True on the angular "
                "axis; use theta_axis(direction='clockwise') to reverse the "
                "direction of travel. See spec/design/polar-axes.md."
            )
        sector = theta.get("sector")
        if sector is not None:
            unit = theta.get("theta_unit") or "radians"
            turn = 360.0 if unit == "degrees" else 2.0 * math.pi
            if sector[1] - sector[0] > turn:
                raise ValueError(
                    f"x axis sector sweep must not exceed one full turn ({turn:g} {unit})"
                )
        radial = self.axis_options.get("y", {})
        r_origin = radial.get("r_origin")
        if r_origin is not None:
            # The first resolved limit is the centre-side ring and the second
            # is the outer ring.  On an ordinary radial axis that means the
            # origin lies at/below r_lo; reversing the axis reverses that
            # inequality too.  Sorting here accepted an origin on the wrong
            # side of a reversed view, which then normalized every visible
            # radius beyond 1 and culled the entire plot.
            r_inner, r_outer = self._range("y")
            if radial.get("type") == "log" and r_origin <= 0:
                raise ValueError("y log axis r_origin must be positive")
            if r_inner < r_outer:
                if not r_origin < r_outer:
                    raise ValueError(
                        "y axis r_origin must be less than the resolved radial maximum"
                    )
                if r_origin > r_inner:
                    raise ValueError("y axis r_origin must not exceed the resolved radial minimum")
            else:
                if not r_origin > r_outer:
                    raise ValueError(
                        "y axis r_origin must be greater than the resolved radial minimum"
                    )
                if r_origin < r_inner:
                    raise ValueError(
                        "y axis r_origin must not be less than the resolved radial maximum"
                    )
        for t in self.traces:
            # heatmap/contour are exempt because a cell grid legitimately
            # carries more cells than the *point* ceiling. Narrowing the gate
            # to that end un-capped bar/column/errorbar as collateral, and a
            # polar bar is the most expensive mark there is — 2*(96+1) verts
            # per wedge against a cartesian quad's 4 — so a million of them
            # built without a word. Name every capped kind explicitly.
            if (
                t.kind in {"line", "scatter", "area", "bar", "column", "errorbar"}
                and t.n_points > POLAR_DIRECT_CEILING
            ):
                # Polar has no decimation or density tier to fall back to
                # (polar-axes.md §7), so past the cap the only honest options
                # are refusing or an unbounded direct draw. Refuse, and say
                # which trace and why.
                raise ValueError(
                    f"polar {t.kind} trace has {t.n_points:,} points, over the "
                    f"{POLAR_DIRECT_CEILING:,}-point polar ceiling: polar traces "
                    "always draw every point (no decimation/density tier yet — "
                    "spec/design/polar-axes.md §7). Reduce the data or bin it "
                    "before charting."
                )

    def _zoom_enabled(self) -> bool:
        """The resolved `zoom` capability.

        `zoom` is the one interaction switch whose default depends on the
        coordinate system: polar resolves it to False (polar-axes.md §8 — the
        centre is a fixed point, so zooming a constant-rim composition crops it
        instead of navigating it), Cartesian to True. Every consumer of the
        resolved value goes through here, so validation and the payload cannot
        disagree about it — they did, and `default_drag_action='zoom'` on a
        polar chart passed construction only to ship the self-contradicting
        `{"zoom": false, "default_drag_action": "zoom"}`.
        """
        value = self.interaction.get("zoom")
        if value is None:
            return self.coords != "polar"
        return value is not False

    def _validate_interaction(self) -> None:
        for name in ("pan_axes", "zoom_axes", "reset_axes", "link_axes"):
            if name in self.interaction:
                self._axis_policy(self.interaction[name], name)
        if "zoom_limits" in self.interaction:
            self._zoom_limits(self.interaction["zoom_limits"])
        action = self.interaction.get("default_drag_action")
        if action is None:
            return
        action = self._default_drag_action(action)
        if action in {"auto", "none"}:
            return
        if self.coords == "polar":
            # A disc has no drag tools at all (polar-axes.md §8), which is why
            # polar's resolved drag mode is `none`: the client returns [] for
            # `pan_axes` and forces `box_zoom`/`select`/`brush` off under polar,
            # whatever the flags say. So every action but `auto`/`none` is
            # accepted-and-inert — the plausible-but-wrong outcome §28 refuses
            # everywhere else in this validator. Radial zoom is unaffected: it is
            # a wheel/button gesture, not a drag.
            raise ValueError(
                f"coords='polar' does not support default_drag_action={action!r}; a "
                "disc has no drag tools (theta pan, box zoom, and rectangular/lasso "
                "selection all lack polar geometry), so only 'auto' and 'none' are "
                "meaningful. Radial zoom is a separate wheel/button capability, "
                "controlled by the `zoom` switch rather than by a drag action. See "
                "spec/design/polar-axes.md."
            )

        def enabled(name: str) -> bool:
            # `zoom` reads through the resolved predicate rather than the raw
            # dict so this can never disagree with what `_interaction_spec`
            # ships. The polar guard above means the two currently agree for
            # every action that reaches here; keeping the indirection is what
            # stops that from silently ceasing to be true.
            if name == "zoom":
                return self._zoom_enabled()
            return self.interaction.get(name, True) is not False

        if action == "pan" and not (enabled("navigation") and enabled("pan")):
            raise ValueError("interaction default_drag_action='pan' requires navigation and pan")
        if action == "zoom" and not (
            enabled("navigation") and enabled("zoom") and enabled("box_zoom")
        ):
            raise ValueError(
                "interaction default_drag_action='zoom' requires navigation, zoom, and box_zoom"
            )
        if action.startswith("select") and not (
            enabled("select") and enabled("brush") and any(t.kind == "scatter" for t in self.traces)
        ):
            raise ValueError(
                f"interaction default_drag_action={action!r} requires select, brush, and pickable data"
            )

    _axis_label_position = staticmethod(_validate.axis_label_position)

    @staticmethod
    def _required_text(value: Any, label: str) -> str:
        if isinstance(value, str):
            return value
        raise ValueError(f"{label} must be a string")

    @staticmethod
    def _pixel_dimension(value: Any, label: str) -> Any:
        if isinstance(value, str):
            if value == "100%":
                return value
            raise ValueError(f'{label} must be a positive integer pixel count or "100%"')
        if isinstance(value, (bool, np.bool_)) or not isinstance(value, (int, np.integer)):
            raise ValueError(f'{label} must be a positive integer pixel count or "100%"')
        out = int(value)
        if out <= 0:
            raise ValueError(f'{label} must be a positive integer pixel count or "100%"')
        return out

    @staticmethod
    def _auto_domain(bounds: Optional[tuple[float, float]]) -> tuple[float, float]:
        """Finite increasing domain for auto-scaled scalar marks.

        Kernels require `hi > lo`; user data does not owe us variance. Expand a
        degenerate domain the same way autorange does so constant histograms and
        heatmaps render instead of tripping an internal precondition.
        """
        if bounds is None:
            return (0.0, 1.0)
        lo, hi = bounds
        if lo == hi:
            pad = abs(lo) * 0.05 or 0.5
            return (lo - pad, hi + pad)
        return (lo, hi)

    @staticmethod
    def _as_float_array(values: Any, label: str) -> np.ndarray:
        arrow = columns._arrow_to_numpy(values)
        if arrow is not None:  # pyarrow channel input: nulls become NaN
            values = arrow[0]
        elif hasattr(values, "to_numpy"):
            values = values.to_numpy()
        arr = np.asarray(values)
        if arr.ndim not in (1, 2):
            raise ValueError(f"{label} must be 1-D or 2-D, got shape {arr.shape}")
        return Figure._real_float_array(arr, label)

    @staticmethod
    def _real_float_array(arr: np.ndarray, label: str) -> np.ndarray:
        if np.issubdtype(arr.dtype, np.bool_):
            raise ValueError(f"{label} must be real numeric, not boolean")
        if arr.dtype == object and any(isinstance(value, (bool, np.bool_)) for value in arr.flat):
            raise ValueError(f"{label} must be real numeric, not boolean")
        if np.issubdtype(arr.dtype, np.complexfloating):
            raise ValueError(f"{label} must be real numeric")
        try:
            return arr.astype(np.float64, copy=False)
        except (TypeError, ValueError) as e:
            raise ValueError(f"{label} must be real numeric") from e

    @staticmethod
    def _bar_value_matrix(values: Any, n_x: int, kind: str) -> np.ndarray:
        arr = Figure._as_float_array(values, f"{kind} y")
        if arr.ndim == 1:
            if len(arr) != n_x:
                raise ValueError(f"{kind} x and y must have equal length, got {n_x} and {len(arr)}")
            return arr.reshape(1, n_x)
        if arr.shape[1] == n_x:
            return arr
        if arr.shape[0] == n_x:
            return arr.T
        raise ValueError(
            f"{kind} 2-D y must have one dimension matching x length {n_x}, got {arr.shape}"
        )

    @staticmethod
    def _series_names(name: Optional[str], series: Optional[list[str]], n_series: int) -> list[str]:
        if series is not None:
            if len(series) != n_series:
                raise ValueError(f"series must have length {n_series}, got {len(series)}")
            names: list[str] = []
            for i, item in enumerate(series):
                if not isinstance(item, str):
                    raise ValueError(f"series[{i}] must be a string")
                names.append(item)
            return names
        if n_series == 1:
            return [name or ""]
        prefix = f"{name} " if name else "series "
        return [f"{prefix}{i + 1}" for i in range(n_series)]

    @staticmethod
    def _series_colors(
        color: Any, colors: Optional[list[str]], n_series: int
    ) -> list[Optional[str]]:
        if colors is not None:
            if len(colors) != n_series:
                raise ValueError(f"colors must have length {n_series}, got {len(colors)}")
            return [_validate.css_color(c, f"colors[{i}]") for i, c in enumerate(colors)]
        if isinstance(color, (list, tuple, np.ndarray)) and not isinstance(color, str):
            color_list: list[Optional[str]] = [
                _validate.css_color(str(c), f"color[{i}]") for i, c in enumerate(color)
            ]
            if len(color_list) != n_series:
                raise ValueError(
                    f"color sequence must have length {n_series}, got {len(color_list)}"
                )
            return color_list
        if color is not None:
            color = _validate.css_color(color, "color")
        return [color for _ in range(n_series)]

    @staticmethod
    def _is_category_like(values: Any) -> bool:
        if hasattr(values, "to_numpy"):
            try:
                values = values.to_numpy()
            except ValueError:
                # pyarrow Arrays with nulls refuse the default zero-copy
                # conversion (ArrowInvalid is a ValueError). This is only a
                # dtype probe, so inspect an empty slice instead of paying an
                # O(n) copy of the column.
                values = values[:0].to_numpy(zero_copy_only=False)
        arr = np.asarray(values)
        return arr.dtype.kind in ("U", "S", "O", "b")

    @staticmethod
    def _category_axis_labels(values: Any, axis: str) -> list[str]:
        # Bare pyarrow string/dictionary/chunked arrays need the copying
        # conversion here; the plain `to_numpy()` raised ArrowInvalid.
        arr = columns.label_ndarray(values, integral_labels=True)
        if arr.ndim != 1:
            raise ValueError(f"{axis} categories must be 1-D, got shape {arr.shape}")
        if arr.dtype.kind == "U":
            # A unicode array cannot hold missing/bytes values, so
            # `category_label` reduces to `str` — and `tolist()` already
            # yields plain `str`. Skips two O(n) Python passes per axis.
            return arr.tolist()
        return [channels.category_label(raw) for raw in arr.astype(object)]

    @staticmethod
    def _materialize_sequence(values: Any) -> Any:
        """Convert a plain list/tuple to an ndarray once, so the category
        probe and label extraction below don't each re-run the same O(n)
        conversion (`np.asarray` of an ndarray is free)."""
        if isinstance(values, (list, tuple)):
            return np.asarray(values)
        return values

    def _category_axis_id(self, axis: str) -> str:
        """Resolve a mark channel dimension to its active declarative axis id."""
        return self._active_axis_ids.get(axis, axis)

    def _axis_positions(self, values: Any, axis: str, *, commit: bool = True) -> np.ndarray:
        values = self._materialize_sequence(values)
        if not self._is_category_like(values):
            return self._as_1d_float(values, f"{axis} values")
        raw_labels = self._category_axis_labels(values, axis)
        axis_id = self._category_axis_id(axis)
        labels = (
            self._axis_categories.setdefault(axis_id, [])
            if commit
            else list(self._axis_categories.get(axis_id, []))
        )
        return self._category_positions(raw_labels, labels)

    @staticmethod
    def _category_positions(raw_labels: list[str], labels: list[str]) -> np.ndarray:
        """Positions for `raw_labels` against `labels`, provisioning new labels
        onto `labels` in first-appearance order (the category-axis contract)."""
        lookup = dict(zip(labels, range(len(labels)), strict=True))
        try:
            # Layered charts resolve the same categories once per mark, so the
            # every-label-known case is the hot one; it runs at C speed.
            return np.fromiter(
                map(lookup.__getitem__, raw_labels), np.float64, count=len(raw_labels)
            )
        except KeyError:
            pass
        # `dict.fromkeys` dedupes at C speed preserving first appearance, so
        # provisioning touches each distinct new label once.
        new_labels = [label for label in dict.fromkeys(raw_labels) if label not in lookup]
        start = len(labels)
        lookup.update(zip(new_labels, range(start, start + len(new_labels)), strict=True))
        labels.extend(new_labels)
        return np.fromiter(map(lookup.__getitem__, raw_labels), np.float64, count=len(raw_labels))

    def _axis_positions_with_labels(
        self, values: Any, axis: str
    ) -> tuple[np.ndarray, Optional[list[str]]]:
        """Uncommitted positions plus the normalized labels (None for numeric
        values), so validate-then-commit callers replay the commit as a label
        merge instead of re-running the O(n) conversion."""
        values = self._materialize_sequence(values)
        if not self._is_category_like(values):
            return self._as_1d_float(values, f"{axis} values"), None
        raw_labels = self._category_axis_labels(values, axis)
        axis_id = self._category_axis_id(axis)
        return self._category_positions(
            raw_labels, list(self._axis_categories.get(axis_id, []))
        ), raw_labels

    def _commit_category_labels(self, raw_labels: list[str], axis: str) -> None:
        axis_id = self._category_axis_id(axis)
        labels = self._axis_categories.setdefault(axis_id, [])
        # Insertion-ordered union: existing labels first, then new ones in
        # first-appearance order — identical to the provisioning loop above.
        merged = dict.fromkeys(labels)
        merged.update(dict.fromkeys(raw_labels))
        if len(merged) > len(labels):
            labels[:] = merged

    def _commit_axis_positions(self, values: Any, axis: str) -> None:
        if values is None:
            return
        values = self._materialize_sequence(values)
        if self._is_category_like(values):
            self._commit_category_labels(self._category_axis_labels(values, axis), axis)

    @staticmethod
    def _broadcast_base(base: Any, n: int, kind: str) -> np.ndarray:
        if np.isscalar(base):
            return np.full(n, Figure._finite_scalar(base, f"{kind} base"), dtype=np.float64)
        arr = Figure._as_1d_float(base, f"{kind} base")
        if len(arr) != n:
            raise ValueError(f"{kind} base must have length {n}, got {len(arr)}")
        return arr

    def _heatmap_axis_positions(self, values: Any, n: int, axis: str) -> np.ndarray:
        if values is None:
            return np.arange(n, dtype=np.float64)
        values = self._materialize_sequence(values)
        is_category = self._is_category_like(values)
        pos = self._axis_positions(values, axis, commit=False)
        if len(pos) != n:
            raise ValueError(f"heatmap {axis} must have length {n}, got {len(pos)}")
        if is_category:
            labels = self._category_axis_labels(values, axis)
            if len(set(labels)) != len(labels):
                raise ValueError(f"heatmap {axis} categories must be unique after normalization")
        return pos

    @staticmethod
    def _cell_edges(centers: np.ndarray, label: str) -> np.ndarray:
        centers = np.asarray(centers, dtype=np.float64)
        if centers.ndim != 1:
            raise ValueError(f"{label} centers must be 1-D")
        if len(centers) == 0:
            raise ValueError(f"{label} needs at least one center")
        if len(centers) == 1:
            return np.array([centers[0] - 0.5, centers[0] + 0.5], dtype=np.float64)
        diffs = np.diff(centers)
        if not np.all(np.isfinite(diffs)) or np.any(diffs <= 0):
            raise ValueError(f"{label} centers must be finite and strictly increasing")
        mids = (centers[:-1] + centers[1:]) / 2.0
        first = centers[0] - diffs[0] / 2.0
        last = centers[-1] + diffs[-1] / 2.0
        return np.concatenate(([first], mids, [last])).astype(np.float64, copy=False)

    def _append_rect_trace(
        self,
        kind: str,
        x0: Any,
        x1: Any,
        y0: Any,
        y1: Any,
        *,
        name: Optional[str],
        color: Optional[str],
        opacity: float,
        role: str,
        orientation: Optional[str] = None,
        color_ch: Optional[ColorChannel] = None,
        stroke_ch: Optional[ColorChannel] = None,
        size_ch: Optional[SizeChannel] = None,
        style_channels: Optional[dict[str, Any]] = None,
        count: Optional[int] = None,
        extra_style: Optional[dict[str, Any]] = None,
    ) -> None:
        name = self._optional_text(name, f"{kind} name")
        opacity = self._opacity(opacity, f"{kind} opacity")
        lengths = {
            self._rect_edge_len(x0, f"{kind} x0"),
            self._rect_edge_len(x1, f"{kind} x1"),
            self._rect_edge_len(y0, f"{kind} y0"),
            self._rect_edge_len(y1, f"{kind} y1"),
        }
        if len(lengths) != 1:
            raise ValueError(f"{kind} rectangle columns must have equal length")
        checkpoint = self._checkpoint()
        try:
            x0c = self.store.ingest(x0)
            x1c = self.store.ingest(x1)
            y0c = self.store.ingest(y0)
            y1c = self.store.ingest(y1)
            # Conventional center/value columns follow the orientation: the
            # pick readout (§16) reports the category-band center and the value
            # end, so a horizontal bar must not read back its x midpoint (half
            # the value) or its y1 edge (category position + half width).
            if orientation == "horizontal":
                xc = self.store.ingest(x1c.values)
                yc = self.store.ingest(y0c.values + (y1c.values - y0c.values) / 2.0)
            else:
                xc = self.store.ingest(x0c.values + (x1c.values - x0c.values) / 2.0)
                yc = self.store.ingest(y1c.values)
            style: dict[str, Any] = {"color": color, "opacity": opacity, "role": role}
            if orientation is not None:
                style["orientation"] = orientation
            if extra_style is not None:
                style.update(extra_style)
            self.traces.append(
                Trace(
                    id=len(self.traces),
                    kind=kind,
                    x=xc,
                    y=yc,
                    x0=x0c,
                    x1=x1c,
                    y0=y0c,
                    y1=y1c,
                    name=name,
                    style=style,
                    color_ch=color_ch,
                    stroke_ch=stroke_ch,
                    size_ch=size_ch,
                    style_channels=style_channels or {},
                    count=count,
                )
            )
        except Exception:
            self._rollback(checkpoint)
            raise

    @staticmethod
    def _rect_edge_len(values: Any, label: str) -> int:
        if hasattr(values, "to_numpy"):
            try:
                # PyArrow arrays with nulls refuse the default zero-copy view;
                # only the length is needed, so a copy is fine here.
                values = values.to_numpy(zero_copy_only=False)
            except TypeError:
                values = values.to_numpy()
        arr = np.asarray(values)
        if arr.ndim != 1:
            raise ValueError(f"{label} must be 1-D, got shape {arr.shape}")
        return len(arr)

    # -- ranges ---------------------------------------------------------------

    def x_range(self) -> tuple[float, float]:
        return self._range("x")

    def y_range(self) -> tuple[float, float]:
        return self._range("y")

    def _range(self, axis_id: str, *, use_domain: bool = True) -> tuple[float, float]:
        opts = self.axis_options.get(axis_id, {})
        fixed = opts.get("domain")
        if use_domain and fixed is not None:
            lo, hi = fixed
            return (hi, lo) if opts.get("reverse") else (lo, hi)

        # Autorange is O(chunks) via zone maps (§22), not an O(n) rescan.
        lo = np.inf
        hi = -np.inf
        dodge_pad = 0.0
        for t in self.traces:
            for col in self._range_columns(t, axis_id):
                lo = min(lo, col.min)
                hi = max(hi, col.max)
            if t.dodge is not None and axis_id == (
                t.y_axis if t.dodge["axis"] == "y" else t.x_axis
            ):
                dodge_pad = max(dodge_pad, float(t.dodge["spread"]) / 2.0)
        if dodge_pad and np.isfinite(lo) and np.isfinite(hi):
            # A dodged cluster may span `spread` of its lane's band (scatter
            # dodge contract): pad every lane end alike so the outer lanes'
            # stacks stay in view and the lanes stay evenly spaced.
            lo -= dodge_pad
            hi += dodge_pad
        if not np.isfinite(lo) or not np.isfinite(hi):
            lo, hi = 0.0, 1.0
        scale = self._axis_scale(axis_id)
        if scale == "log":
            positive_los: list[float] = []
            positive_his: list[float] = []
            for t in self.traces:
                for col in self._range_columns(t, axis_id):
                    if np.isfinite(col.zone.positive_min):
                        positive_los.append(col.zone.positive_min)
                        positive_his.append(col.zone.positive_max)
            if not positive_los:
                raise ValueError(f"{axis_id} log axis requires at least one positive value")
            lo, hi = min(positive_los), max(positive_his)
        if self.coords == "polar" and self._axis_dim(axis_id) == "x":
            categories = self._axis_categories.get(axis_id)
            if categories:
                # Categorical theta keeps data in category-index coordinates;
                # the renderer maps those indices evenly across the authored
                # sector (or the default full turn). Returning angular units
                # here made category 2 mean two radians and broke bar bands.
                return (0.0, float(len(categories) - 1))
            # Numeric theta is used directly as an angle, never rescaled into
            # the axis range. The independent `sector` field governs partial
            # layout/clipping; this range remains the full-turn tick domain.
            unit = self.axis_options.get(axis_id, {}).get("theta_unit") or "radians"
            return (0.0, 360.0) if unit == "degrees" else (0.0, 2.0 * math.pi)
        configured_margin = opts.get("margin")
        if lo == hi and configured_margin is None:
            if (
                self.coords == "polar"
                and self._axis_dim(axis_id) == "y"
                and scale != "log"
                # Zero is the Unix epoch on a time axis, not a centre, so
                # pinning there spanned the disc from 1970 to the datum and
                # parked its ring on the rim. Time takes the ordinary pad.
                and self._axis_kind(axis_id) != "time"
            ):
                # Constant-radius data must not bypass the centre-origin
                # default below: padding a singleton r=5 to [4.75, 5.25] draws
                # a unit circle as a ring floating mid-disc, exactly the
                # picture the polar branch exists to forbid. Same rule as the
                # non-singleton branch: centre origin, no outer pad.
                lo_out = min(0.0, lo)
                hi_out = hi if hi > lo_out else lo_out + 1.0
                return (hi_out, lo_out) if opts.get("reverse") else (lo_out, hi_out)
            pad = abs(lo) * 0.05 or 0.5
            lo, hi = lo - pad, hi + pad
            if scale == "log" and lo <= 0:
                lo = hi / 10.0
            return (hi, lo) if opts.get("reverse") else (lo, hi)
        if lo == hi:
            # Match pyplot's singleton extent: an explicit margin is applied
            # to a stable unit interval instead of being silently replaced by
            # the core's legacy 5% nonsingular fallback.
            hi = lo + 1.0
        margin = 0.03 if configured_margin is None else configured_margin
        if scale == "log" and configured_margin is not None:
            transformed_lo, transformed_hi = np.log10((lo, hi))
            pad = (transformed_hi - transformed_lo) * margin
            # A wide domain can drive the padded exponent past the smallest
            # representable double, leaving a log axis with a non-positive
            # lower bound. Floor it the same way the default-margin branch
            # does, without the ``lo / 10.0`` clamp that would override an
            # authored margin.
            out_lo = max(10.0 ** (transformed_lo - pad), np.nextafter(0.0, 1.0))
            out_hi = 10.0 ** (transformed_hi + pad)
        else:
            pad = (hi - lo) * margin
            out_lo = lo - pad
            out_hi = hi + pad
        if self.coords == "polar" and self._axis_dim(axis_id) == "y":
            # The radial axis starts at the centre unless asked otherwise
            # (matplotlib's default rmin=0). A radial axis padded away from
            # zero is actively misleading: it puts the smallest datum at the
            # centre, so a 5%-variation series reads as radiating from nothing.
            # An explicit domain/bounds still wins — it short-circuits above.
            # Log radius has no zero and already resolved its positive extent
            # above. Linear/symlog keep the established centre-origin default.
            # `min(0.0, lo)` collapsed to `lo` once the data went negative,
            # which threw the pad away and produced the very picture this
            # branch forbids: four readings within 0.7% of each other resolved
            # to [-100.8, -100.1] and drew as a full-disc star. Centre origin
            # is only meaningful when zero is an end of the range — below zero
            # it is vacuous, so keep the ordinary padded extent there.
            # A TIME radius is the exception: its zero is 1 January 1970, so a
            # centre origin puts every modern instant in a hairline ring at the
            # rim (twelve consecutive days out of ~1.7e12 ms resolved to a band
            # 0.0006% of the radius wide) and the axis reads as a solid disc
            # edge. Zero is not a meaningful radial origin for an instant, so a
            # time radius keeps the ordinary padded extent — the same reasoning
            # that already exempts a negative floor below.
            if self._axis_kind(axis_id) == "time":
                return (out_hi, out_lo) if opts.get("reverse") else (out_lo, out_hi)
            if self._axis_kind(axis_id) == "time":
                # Zero is the Unix epoch, not a centre. Pinning a time radius
                # there spanned the disc from 1970 to the data and parked every
                # ring at the rim; a singleton instant was the worst case. Time
                # keeps the ordinary padded window, like the cartesian axis.
                return (out_hi, out_lo) if opts.get("reverse") else (out_lo, out_hi)
            if scale == "log":
                out_lo = lo
            elif lo >= 0.0:
                out_lo = 0.0
            # else: keep the padded out_lo computed above.
            # No outer pad when the centre is the origin: the outermost ring
            # should be the data max, matching how matplotlib and Plotly frame
            # a polar plot. A negative floor keeps its pad on both sides so the
            # range stays symmetric about the data. An explicit `margin` is an
            # authored request for that pad, and dropping it was the third way
            # the polar radial axis accepted a keyword and ignored it: keep the
            # padded outer ring whenever one was asked for.
            if (lo >= 0.0 or scale == "log") and configured_margin is None:
                out_hi = hi
            return (out_hi, out_lo) if opts.get("reverse") else (out_lo, out_hi)
        anchor = self._zero_baseline_anchor(axis_id)
        if anchor == "lo" and lo == 0.0 and hi > 0.0:
            out_lo = 0.0
        elif anchor == "hi" and hi == 0.0 and lo < 0.0:
            out_hi = 0.0
        if scale == "log" and configured_margin is None:
            out_lo = max(out_lo, lo / 10.0, np.nextafter(0.0, 1.0))
        return (out_hi, out_lo) if opts.get("reverse") else (out_lo, out_hi)

    def _zero_baseline_anchor(self, axis_id: str) -> Optional[str]:
        """Pin zero to the plot edge for positive/negative rectangle charts.

        Histograms and bars encode their baseline as a rectangle edge. Padding
        away from that edge makes the bars visually float above the axis, so the
        value axis keeps zero flush when every mark extends in one direction.
        """
        axis = self._axis_dim(axis_id)
        for t in self.traces:
            # Only rectangle families have a sticky zero edge. Segment-based
            # marks such as stem/errorbar also carry x0/x1/y0/y1 columns, but
            # Matplotlib pads their baseline like ordinary line data.
            if t.kind not in {"bar", "column", "histogram"}:
                continue
            if axis == "x" and t.x_axis != axis_id:
                continue
            if axis == "y" and t.y_axis != axis_id:
                continue
            if t.x0 is None or t.x1 is None or t.y0 is None or t.y1 is None:
                continue
            base = t.x0.values if axis == "x" else t.y0.values
            value = t.x1.values if axis == "x" else t.y1.values
            # Ask the questions as masked predicates rather than compacting
            # `base`/`value` down to their finite rows first: the compaction
            # allocates and copies two full columns per axis per build, and
            # every question here is a single "does any row violate this?".
            finite = np.isfinite(base) & np.isfinite(value)
            if not finite.any():
                continue
            if (finite & (base != 0.0)).any():
                continue
            if not (finite & (value < 0.0)).any():
                return "lo"
            if not (finite & (value > 0.0)).any():
                return "hi"
        return None

    def _axis_scale(self, axis_id: str) -> str:
        scale = self.axis_options.get(axis_id, {}).get("type")
        return scale if scale in {"log", "symlog"} else "linear"

    def _axis_coord(self, axis_id: str, values: Any) -> np.ndarray:
        """Map values to axis coordinates for screen-space aggregation."""
        v = np.asarray(values, dtype=np.float64)
        scale = self._axis_scale(axis_id)
        if scale == "log":
            with np.errstate(divide="ignore", invalid="ignore"):
                return np.where(v > 0.0, np.log10(v), np.nan)
        if scale == "symlog":
            constant = float(self.axis_options.get(axis_id, {}).get("constant") or 1.0)
            return np.sign(v) * np.log1p(np.abs(v) / constant)
        return v

    def _axis_kind(self, axis_id: str) -> str:
        axis = self._axis_dim(axis_id)
        forced = self.axis_options.get(axis_id, {}).get("type")
        if forced == "time":
            return "time"
        if axis_id in self._axis_categories:
            return "category"
        for t in self.traces:
            if axis == "x" and t.x_axis != axis_id:
                continue
            if axis == "y" and t.y_axis != axis_id:
                continue
            col = t.x if axis == "x" else t.y
            if col.kind == "time_ms":
                return "time"
        return "linear"

    # Trace kinds whose emitters route rows through `_log_visible_mask`
    # (`_payload.py`) and therefore drop non-positive coordinates on a log
    # axis under every `nonpositive` policy. The rectangle/segment families
    # ship every row and let the renderer apply the policy per endpoint
    # (`clip` to below the visible range, `mask` to not drawn), so nothing is
    # lost there and nothing to report.
    _LOG_DROPPING_KINDS = frozenset({"scatter", "line", "area", "error_band"})

    def _warn_log_nonpositive_drop(self, axis_id: str, policy: Optional[str]) -> None:
        """Log is undefined at zero and below, so those rows are not drawn.

        Dropping them is allowed but must never be silent (§28): report the
        axis, how many rows went, and the ways out. `nonpositive="mask"` is
        the user stating exactly that policy — masked rows are not drawn —
        so it is honored silently. `nonpositive="clip"` is honored by the
        rectangle and segment families only: a point or polyline vertex has
        nowhere to clip to, so those rows are still dropped and the warning
        says so instead of letting the setting hide a drop it cannot
        prevent. Zone maps keep the all-positive case O(chunks); the O(n)
        count runs only on a column that provably holds a value <= 0 (`min`
        ignores NaN and ±inf, which the finiteness pass drops on every axis
        regardless).
        """
        if policy == "mask":
            return
        dropped = 0
        total = 0
        for t in self.traces:
            if t.kind not in self._LOG_DROPPING_KINDS:
                continue
            cols = self._range_columns(t, axis_id)
            if not cols:
                continue
            total += t.n_points
            if not any(col.min <= 0 for col in cols):
                continue
            # One mask per trace: area rows fail on `y` and `base` together
            # and must count once.
            rejected = np.zeros(t.n_points, dtype=bool)
            for col in cols:
                values = col.values
                if len(values) == len(rejected):
                    rejected |= values <= 0
            dropped += int(np.count_nonzero(rejected))
        if not dropped:
            return
        which = self._axis_dim(axis_id)
        if policy == "clip":
            situation = (
                f"{axis_id} axis is log-scaled with nonpositive='clip', which clips "
                "rectangle and segment marks per endpoint but cannot place a point "
                f"or polyline vertex: {dropped} of {total} scatter/line/area/"
                "error_band points with non-positive coordinates on it are not "
                "drawn."
            )
        else:
            situation = (
                f"{axis_id} axis is log-scaled and {dropped} of {total} points have "
                "non-positive coordinates on it (log is undefined there), so they "
                "are not drawn."
            )
        warnings.warn(
            f"{situation} Pass xy.{which}_axis(type_='log', nonpositive='mask') "
            "to state that policy explicitly and silence this warning, or "
            "type_='symlog' to show zero and negative values.",
            RuntimeWarning,
            stacklevel=4,
        )

    def _axis_spec(self, axis_id: str, range_: tuple[float, float]) -> dict[str, Any]:
        axis = self._axis_dim(axis_id)
        opts = self.axis_options.get(axis_id, {})
        if axis_id == "x":
            label = self.x_label
        elif axis_id == "y":
            label = self.y_label
        else:
            label = opts.get("label")
        label = self._optional_text(label, f"{axis}_label")
        label_position = self._axis_label_position(
            opts.get("label_position"), f"{axis_id} axis label_position"
        )
        label_offset = self._optional_finite_scalar(
            opts.get("label_offset"), f"{axis_id} axis label_offset"
        )
        label_angle = self._optional_finite_scalar(
            opts.get("label_angle"), f"{axis_id} axis label_angle"
        )
        tick_count = self._optional_positive_int(
            opts.get("tick_count"), f"{axis_id} axis tick_count"
        )
        tick_label_angle = self._optional_finite_scalar(
            opts.get("tick_label_angle"), f"{axis_id} axis tick_label_angle"
        )
        tick_label_strategy = self._axis_tick_label_strategy(
            opts.get("tick_label_strategy"), f"{axis_id} axis tick_label_strategy"
        )
        tick_label_anchor = self._axis_tick_label_anchor(
            opts.get("tick_label_anchor"), f"{axis_id} axis tick_label_anchor"
        )
        tick_label_min_gap = (
            None
            if opts.get("tick_label_min_gap") is None
            else self._nonnegative_scalar(
                opts.get("tick_label_min_gap"), f"{axis_id} axis tick_label_min_gap"
            )
        )
        kind = self._axis_kind(axis_id)
        spec: dict[str, Any] = {
            "id": axis_id,
            "kind": kind,
            "label": label,
            "range": list(range_),
            "side": opts.get("side", "bottom" if axis == "x" else "left"),
        }
        if opts.get("tick_sides") is not None:
            spec["tick_sides"] = list(opts["tick_sides"])
        if opts.get("tick_label_sides") is not None:
            spec["tick_label_sides"] = list(opts["tick_label_sides"])
        if label_position is not None:
            spec["label_position"] = label_position
        if label_offset is not None:
            spec["label_offset"] = label_offset
        if label_angle is not None:
            spec["label_angle"] = label_angle
        if tick_count is not None:
            spec["tick_count"] = tick_count
        if opts.get("tick_values") is not None:
            spec["tick_values"] = list(opts["tick_values"])
        if opts.get("minor_tick_values") is not None:
            spec["minor_tick_values"] = list(opts["minor_tick_values"])
        if opts.get("tick_labels") is not None:
            spec["tick_labels"] = list(opts["tick_labels"])
        if tick_label_angle is not None:
            spec["tick_label_angle"] = tick_label_angle
        if tick_label_strategy is not None:
            spec["tick_label_strategy"] = tick_label_strategy
        if tick_label_anchor is not None:
            spec["tick_label_anchor"] = tick_label_anchor
        if tick_label_min_gap is not None:
            spec["tick_label_min_gap"] = tick_label_min_gap
        scale = self._axis_scale(axis_id)
        if scale != "linear":
            spec["scale"] = scale
        if scale == "symlog":
            spec["constant"] = opts.get("constant") or 1.0
        if scale == "log":
            if opts.get("nonpositive") is not None:
                spec["nonpositive"] = opts["nonpositive"]
            self._warn_log_nonpositive_drop(axis_id, opts.get("nonpositive"))
        if opts.get("reverse"):
            spec["reverse"] = True
        if opts.get("domain") is not None:
            spec["domain"] = list(opts["domain"])
        bounds = opts.get("bounds")
        if bounds == "data":
            # Resolve once on the Python side so the client receives concrete
            # limits even when an independent explicit domain sets view0.
            bounds = self._range(axis_id, use_domain=False)
        if bounds is not None:
            spec["bounds"] = sorted(bounds)
        if opts.get("minor_style"):
            spec["minor_style"] = dict(opts["minor_style"])
        if opts.get("format") is not None:
            spec["format"] = opts["format"]
        style = styles.compile_axis_style(opts.get("style"), f"{axis_id} axis style")
        if style:
            spec["style"] = style
        if kind == "category":
            spec["categories"] = list(self._axis_categories.get(axis_id, []))
        if self.coords == "polar" and self._axis_dim(axis_id) == "x":
            # Angular configuration rides the x (theta) axis. Defaults are
            # spelled out rather than omitted so the client and both exporters
            # read one resolved value instead of each re-deriving a fallback.
            unit = opts.get("theta_unit") or "radians"
            spec["theta_unit"] = unit
            spec["theta_zero"] = "E" if opts.get("theta_zero") is None else opts["theta_zero"]
            spec["theta_direction"] = opts.get("theta_direction") or "counterclockwise"
            turn = 360.0 if unit == "degrees" else 2.0 * math.pi
            spec["sector"] = list(opts.get("sector") or (0.0, turn))
            spec["grid_shape"] = opts.get("grid_shape") or "circular"
        if self.coords == "polar" and self._axis_dim(axis_id) == "y":
            # `hole` is always resolved on the wire. `r_origin` stays optional:
            # when absent, renderers use the current visible r_lo, so radial
            # zoom keeps the ordinary centre origin without a spec rewrite.
            spec["hole"] = opts.get("hole") or 0.0
            if opts.get("r_origin") is not None:
                spec["r_origin"] = opts["r_origin"]
        return spec

    def _range_columns(self, t: Trace, axis_id: str) -> list[Column]:
        axis = self._axis_dim(axis_id)
        if axis == "x" and t.x_axis != axis_id:
            return []
        if axis == "y" and t.y_axis != axis_id:
            return []
        if t.kind in {"area", "error_band"} and t.base is not None:
            return [t.x] if axis == "x" else [t.y, t.base]
        if (
            t.kind == "triangle_mesh"
            and t.x0 is not None
            and t.x1 is not None
            and t.y0 is not None
            and t.y1 is not None
        ):
            return [t.x0, t.x1, t.x] if axis == "x" else [t.y0, t.y1, t.y]
        if t.kind == "ribbon":
            # x is just the two faces; y needs all four span edges, two of
            # which ride in the `x`/`y` slots (ribbon geometry contract).
            if t.x0 is None or t.x1 is None or t.y0 is None or t.y1 is None:
                raise ValueError("ribbon trace missing geometry columns")
            return [t.x0, t.x1] if axis == "x" else [t.y0, t.y1, t.x, t.y]
        if t.kind == "funnel":
            # The generic x/y slots carry the trailing CROSS edges (funnel
            # geometry contract), so they range on the cross axis — x for a
            # vertical funnel, y for a horizontal one.
            if t.x0 is None or t.x1 is None or t.y0 is None or t.y1 is None:
                raise ValueError("funnel trace missing geometry columns")
            if str(t.style.get("orientation", "vertical")) == "vertical":
                return [t.x0, t.x1, t.x, t.y] if axis == "x" else [t.y0, t.y1]
            return [t.x0, t.x1] if axis == "x" else [t.y0, t.y1, t.x, t.y]
        if t.x0 is not None and t.x1 is not None and t.y0 is not None and t.y1 is not None:
            return [t.x0, t.x1] if axis == "x" else [t.y0, t.y1]
        return [t.x if axis == "x" else t.y]

    # -- payload --------------------------------------------------------------

    def _interaction_spec(self) -> dict[str, Any]:
        self._validate_interaction()
        spec: dict[str, Any] = {}
        for name in (
            "hover",
            "click",
            "select",
            "brush",
            "crosshair",
            "navigation",
            "pan",
            "zoom",
            "wheel_zoom",
            "box_zoom",
            "zoom_buttons",
            "double_click_reset",
            "link_select",
            "history",
        ):
            if name in self.interaction:
                spec[name] = self._bool_param(self.interaction[name], f"interaction {name}")
        if "zoom" not in self.interaction and not self._zoom_enabled():
            # Polar zoom is OFF by default (polar-axes.md §8). The centre is a
            # fixed point of the transform and r_lo is pinned, so zooming in
            # only crops the rim while the geometry stays welded to the middle
            # of the disc — on a pie, radial bar, or radar, whose radius is a
            # constant rim or a fixed frame, that reads as broken rather than as
            # navigation. A composition whose RADIUS is a measured quantity
            # (`wind_rose`, where it is a frequency count) opts back in by
            # shipping `zoom=True`, as does any author via
            # `xy.interaction_config(zoom=True)`; an ordinary `polar_chart` whose
            # radius IS data is expected to do the same.
            #
            # Resolved HERE and shipped explicitly, against §5.2's "unspecified
            # keys stay absent" rule, for two reasons: the client cannot make
            # this decision (`Chart.kind` never reaches the wire — every polar
            # figure looks identical to it), and §28 requires the choice to be
            # on the wire rather than re-derived per renderer. The predicate is
            # `_zoom_enabled` so validation resolves the same default this ships.
            spec["zoom"] = False
        for name in ("pan_axes", "zoom_axes", "reset_axes", "link_axes"):
            if name in self.interaction:
                spec[name] = self._axis_policy(self.interaction[name], name)
        if "zoom_limits" in self.interaction:
            spec["zoom_limits"] = self._zoom_limits(self.interaction["zoom_limits"])
        if "default_drag_action" in self.interaction:
            spec["default_drag_action"] = self._default_drag_action(
                self.interaction["default_drag_action"]
            )
        link_group = self.interaction.get("link_group")
        if link_group is not None:
            group = self._optional_text(link_group, "interaction link_group")
            if not group:
                raise ValueError("interaction link_group must be a non-empty string or None")
            spec["link_group"] = group
        return spec

    def _mark_style_spec(self) -> dict[str, Any]:
        spec: dict[str, Any] = {}
        for state in ("hover", "selected", "unselected"):
            style = self._optional_state_style(self.mark_style.get(state), f"mark_style {state}")
            if style:
                spec[state] = style
        return spec

    def dom_class_strings(self) -> list[str]:
        """Every DOM class string this figure emits, deduped in insertion order.

        Contract: this is the *complete* set of class strings that can reach
        the DOM — the chart root (``class_name``), the chrome slots
        (``class_names`` values, including component-local classes merged into
        those slots), and annotation labels (``annotation["class_name"]`` when
        the annotation has text).
        Per-trace mark ``class_name`` values are adapter-only metadata for
        canvas geometry and do not create DOM nodes. The Reflex adapter joins
        this inventory into the Tailwind scan manifest for static charts (XYBF
        payloads are opaque to Tailwind's source scan), so this method must be
        extended whenever a new DOM class-carrying surface is added.
        """
        class_strings: list[str] = []
        seen: set[str] = set()

        def add(value: Any) -> None:
            if isinstance(value, str) and value.strip() and value not in seen:
                seen.add(value)
                class_strings.append(value)

        add(self.class_name)
        for value in self.class_names.values():
            add(value)
        for annotation in self.annotations:
            if annotation.get("text"):
                add(annotation.get("class_name"))
        return class_strings

    def _dom_spec(self) -> dict[str, Any]:
        dom: dict[str, Any] = {}
        class_name = self._optional_text(self.class_name, "class_name")
        if class_name:
            dom["class_name"] = class_name
        class_names = self._string_mapping(self.class_names, "class_names")
        validate_dom_slots(class_names, "class_names")
        if class_names:
            dom["class_names"] = class_names
        validate_dom_slots(self.chrome_styles, "chrome_styles")
        style = self._style_mapping(self.style, "style")
        if style:
            dom["style"] = style
        styles = {
            slot: self._style_mapping(slot_style, f"chrome_styles[{slot!r}]")
            for slot, slot_style in self.chrome_styles.items()
        }
        styles = {slot: slot_style for slot, slot_style in styles.items() if slot_style}
        if styles:
            dom["styles"] = styles
        return dom

    # -- per-kind payload emitters (extend here for new chart types) ---------

    def _rect_finite_sel(
        self,
        t: Trace,
        x0v: np.ndarray,
        x1v: np.ndarray,
        y0v: np.ndarray,
        y1v: np.ndarray,
    ) -> Optional[np.ndarray]:
        """Rows that can safely become rectangle vertices, or None for all rows."""
        geometry = (t.x0, t.x1, t.y0, t.y1)
        if any(column is None for column in geometry):
            raise ValueError(f"{t.kind} trace missing rectangle columns")
        # Zone maps already prove most generated rectangles fully finite. Scan
        # only columns that can actually reject a row; the native query keeps
        # this allocation-free when all candidates remain valid.
        candidates = [
            values
            for column, values in zip(geometry, (x0v, x1v, y0v, y1v), strict=True)
            if column is not None and column.zone.null_count
        ]
        # A rectangle whose continuous color or size is non-finite is not
        # drawn either (§19) — the same rule, probe, and helper as the point
        # tier's `_finite_sel`: the cached `isfinite().all()` verdict keeps
        # the all-finite common case off the native scan, and a channel is a
        # candidate only when it really holds a non-finite value. Resolved
        # categorical codes are u8/u32 and therefore always finite; no
        # source-sized pass is needed for them.
        candidates.extend(channels.nonfinite_channel_arrays(t, len(x0v)))
        if not candidates:
            return None
        return kernels.valid_indices_f64(tuple(candidates))

    # -- channel & density helpers -------------------------------------------

    # Interaction handlers live in interaction.py (§17/§34); these delegates are
    # the public API the widget and users call.

    def density_view(
        self, trace_id: int, x0: float, x1: float, y0: float, y1: float, w: int, h: int
    ) -> tuple[dict[str, Any], list[bytes]]:
        """Re-bin a density-mode scatter's aggregation grid for a new viewport."""
        return interaction.density_view(self, trace_id, x0, x1, y0, y1, w, h)

    def pick(
        self, trace_id: int, index: int, drill_seq: Optional[int] = None
    ) -> Optional[dict[str, Any]]:
        """Exact source-row readout for a hover/pick; `index` is a shipped
        vertex index, translated to a canonical row when NaN rows were dropped
        at ship time. Pass the client's `drill_seq` to reject a pick that
        raced a drill update (wrong index space → None, never a wrong row)."""
        return interaction.pick(self, trace_id, index, drill_seq)

    def select_range(
        self, x0: float, x1: float, y0: float, y1: float, trace_id: Optional[int] = None
    ) -> dict[int, np.ndarray]:
        """Box-select: the canonical row indices inside the box, per scatter trace."""
        return interaction.select_range(self, x0, x1, y0, y1, trace_id)

    def select_polygon(self, points: Any, trace_id: Optional[int] = None) -> dict[int, np.ndarray]:
        """Lasso-select → canonical indices per scatter trace."""
        return interaction.select_polygon(self, points, trace_id)

    def to_shipped_indices(self, trace_id: int, canonical: np.ndarray) -> np.ndarray:
        """Canonical rows → shipped vertex positions (the client's mask space)."""
        return interaction.to_shipped_indices(self, trace_id, canonical)

    def decimate_view(
        self, x0: float, x1: float, px_width: int
    ) -> tuple[dict[str, Any], list[bytes]]:
        """Re-decimate the visible line windows on zoom, re-centering the
        f32 upload offsets so precision holds at deep zoom."""
        return interaction.decimate_view(self, x0, x1, px_width)

    def legend_toggle(self, trace_id: int, hidden: bool, category: Optional[int] = None) -> None:
        """Record a legend visibility toggle: whole trace, or one categorical
        code. Selections, decimation, and density re-bins honor it (§34)."""
        interaction.legend_toggle(self, trace_id, hidden, category)

    def append(
        self,
        trace_id: int,
        x: Any,
        y: Any,
        *,
        color: Any = None,
        size: Any = None,
        stroke: Any = None,
        opacity: Any = None,
        alpha: Any = None,
        stroke_width: Any = None,
        symbol: Any = None,
    ) -> tuple[dict[str, Any], list[memoryview]]:
        """Streaming append: extend a scatter/line trace's canonical columns
        and get the client refresh message back. The widget's `append` sends
        it; headless callers can inspect or discard it. Payloads stay
        screen-bounded, so this is O(pixels) on the wire regardless of how
        much data has accumulated."""
        return interaction.append_data(
            self,
            trace_id,
            x,
            y,
            color,
            size,
            stroke,
            opacity,
            alpha,
            stroke_width,
            symbol,
        )

    # -- unified view state (spec/design/view-state.md) ---------------------

    def _validated_state_ranges(self, ranges: Any) -> dict[str, list[float]]:
        """Validate a partial ranges mapping against the declared axes.

        Boundary rules match the §2 state document: exact axis IDs only,
        finite ``[lo, hi]`` pairs, no coercion of NaN/infinity.
        """
        if not isinstance(ranges, dict) or not ranges:
            raise ValueError("ranges must be a non-empty mapping of axis id to (lo, hi)")
        out: dict[str, list[float]] = {}
        for axis_id, pair in ranges.items():
            if axis_id not in self.axis_options:
                raise ValueError(f"unknown axis id {axis_id!r}")
            if not isinstance(pair, (tuple, list)) or len(pair) != 2:
                raise ValueError(f"range for axis {axis_id!r} must be a (lo, hi) pair")
            lo, hi = float(pair[0]), float(pair[1])
            if not math.isfinite(lo) or not math.isfinite(hi) or lo == hi:
                raise ValueError(f"range for axis {axis_id!r} must be finite and non-empty")
            out[axis_id] = [lo, hi]
        return out

    @staticmethod
    def _validated_state_selection(
        range: Any = None, polygon: Any = None
    ) -> Optional[dict[str, Any]]:
        """Normalize a geometric selection to its §2 wire shape (or None)."""
        if range is not None and polygon is not None:
            raise ValueError("pass range= or polygon=, not both")
        if range is not None:
            if isinstance(range, dict):
                try:
                    values = [float(range[key]) for key in ("x0", "x1", "y0", "y1")]
                except (KeyError, TypeError, ValueError) as exc:
                    raise ValueError("selection range must supply finite x0, x1, y0, y1") from exc
            else:
                try:
                    values = [float(v) for v in range]
                except (TypeError, ValueError) as exc:
                    raise ValueError(
                        "selection range must be a (x0, x1, y0, y1) tuple or dict"
                    ) from exc
                if len(values) != 4:
                    raise ValueError("selection range must have exactly x0, x1, y0, y1")
            if not all(math.isfinite(v) for v in values):
                raise ValueError("selection range must be finite")
            x0, x1, y0, y1 = values
            return {"range": {"x0": x0, "x1": x1, "y0": y0, "y1": y1}}
        if polygon is not None:
            try:
                points = [[float(p[0]), float(p[1])] for p in polygon]
            except (TypeError, ValueError, IndexError) as exc:
                raise ValueError("selection polygon must be a sequence of (x, y)") from exc
            if len(points) < 3:
                raise ValueError("selection polygon needs at least 3 points")
            if not all(math.isfinite(v) for point in points for v in point):
                raise ValueError("selection polygon must be finite")
            return {"polygon": points}
        return None

    def state_patch_message(
        self,
        *,
        ranges: Any = None,
        selection: Any = _STATE_UNSET,
        animate: bool = True,
        history: bool = True,
    ) -> dict[str, Any]:
        """Build one §8 ``state_patch`` message (merge-patch semantics: absent
        keys leave that facet of the client state alone)."""
        state: dict[str, Any] = {"v": 1}
        if ranges is not None:
            state["ranges"] = self._validated_state_ranges(ranges)
        if selection is not _STATE_UNSET:
            state["selection"] = selection
        if "ranges" not in state and "selection" not in state:
            raise ValueError("state patch must change ranges or selection")
        return {
            "type": "state_patch",
            "state": state,
            "animate": bool(animate),
            "history": bool(history),
        }

    def view_nav_message(self, axes: Any = None) -> dict[str, Any]:
        """Build the §8 ``view_nav`` reset message (axes=None → the client's
        configured reset_axes)."""
        message: dict[str, Any] = {"type": "view_nav", "op": "reset"}
        if axes is not None:
            message["axes"] = self._axis_policy(tuple(axes), "reset axes")
        return message

    def selection_rows_message(self, rows: Any) -> tuple[dict[str, Any], list[bytes]]:
        """Kernel-resolve a per-trace row-index selection into the same binary
        mask buffers the gesture selection path ships (§5.1). Rows-selections
        are non-durable by design; the client applies them outside history."""
        if rows is None:
            raise ValueError("rows selection requires per-trace row indices")
        if not isinstance(rows, dict):
            rows = {0: rows}
        traces: list[dict[str, Any]] = []
        out: list[bytes] = []
        total = 0
        for trace_id, indices in rows.items():
            tid = int(trace_id)
            if not 0 <= tid < len(self.traces):
                raise ValueError(f"unknown trace id {trace_id!r}")
            raw = np.asarray(indices)
            # Canonical row indices are validated here, before the uint32
            # wire encoding: a negative or oversized value would otherwise
            # wrap/ship silently (-1 -> 4294967295) and inflate `total`
            # while the browser highlights nothing (staff-review finding).
            integral = raw.size == 0 or (
                raw.dtype != np.bool_
                and (
                    np.issubdtype(raw.dtype, np.integer)
                    or (
                        np.issubdtype(raw.dtype, np.floating)
                        and bool(np.all(np.isfinite(raw)))
                        and bool(np.all(np.equal(np.mod(raw, 1), 0)))
                    )
                )
            )
            if not integral:
                raise ValueError(
                    f"row indices for trace {tid} must be integers, got dtype {raw.dtype}"
                )
            idx = np.unique(np.asarray(raw, dtype=np.int64).ravel())
            n_rows = len(self.traces[tid].x)
            if idx.size and (int(idx[0]) < 0 or int(idx[-1]) >= n_rows):
                raise ValueError(
                    f"row indices for trace {tid} must be in [0, {n_rows}), "
                    f"got {int(idx[0])}..{int(idx[-1])}"
                )
            wire_idx = self.to_shipped_indices(tid, idx)
            traces.append(
                {
                    "id": tid,
                    "count": int(len(wire_idx)),
                    "buf": len(out),
                    "drill_seq": self.traces[tid].drill_seq,
                }
            )
            out.append(wire_idx.tobytes())
            # Deduplicated, validated canonical rows — not the raw request
            # length and not only the currently-shipped subset.
            total += int(idx.size)
        return {"type": "selection_rows", "traces": traces, "total": total}, out

    def view_state(self) -> dict[str, Any]:
        """The last committed durable state (§5.1). Served from the kernel's
        event-fed cache — no client round-trip; reads are eventually
        consistent and start at the home ranges before any event arrives."""
        if self._view_state_ranges is not None:
            ranges = {axis_id: list(pair) for axis_id, pair in self._view_state_ranges.items()}
        else:
            ranges = {axis_id: list(self._range(axis_id)) for axis_id in self.axis_options}
        selection = self._view_state_selection
        if isinstance(selection, dict):
            selection = dict(selection)
        return {"v": 1, "ranges": ranges, "selection": selection}

    def _record_view_ranges(self, ranges: dict[str, list[float]]) -> None:
        """Fold a committed view event's ranges into the state cache."""
        if self._view_state_ranges is None:
            self._view_state_ranges = {
                axis_id: list(self._range(axis_id)) for axis_id in self.axis_options
            }
        for axis_id, pair in ranges.items():
            if axis_id in self.axis_options:
                self._view_state_ranges[axis_id] = [float(pair[0]), float(pair[1])]

    def _record_selection(self, selection: Optional[dict[str, Any]]) -> None:
        """Fold a committed selection into the state cache; rows-selections
        are recorded only as the opaque ``{"rows": true}`` marker (§2)."""
        self._view_state_selection = selection

    # -- output -----------------------------------------------------------

    def widget(self) -> Any:
        if self._widget is None:
            from .widget import FigureWidget

            self._widget = FigureWidget(self)
        return self._widget

    def show(self, display: Optional[str] = None) -> Any:
        """The live widget, or a standalone-HTML view when the html display
        host is selected (reflex-shaped-api.md §3.3: "auto" falls back to
        html only on WASM kernels, whose prebuilt frontends cannot load the
        anywidget extension)."""
        if export.notebook_display_mode(display) == "widget":
            return self.widget()
        return export.HtmlView(self._repr_html_())

    def _ipython_display_(self) -> None:
        from IPython.display import display  # type: ignore[import-not-found]

        if export.notebook_display_mode() == "widget":
            display(self.widget())
        else:
            display({"text/html": self._repr_html_()}, raw=True)

    def to_html(
        self,
        path: Optional[str | PathLike[str]] = None,
        *,
        custom_css: Optional[str] = None,
        animation_progress: Optional[float] = None,
    ) -> str:
        """Standalone interactive HTML: JS client + spec + base64 buffers in
        one self-contained file (base64 carries a ~33% size tax). `custom_css`
        injects an author stylesheet so `class_names` utility classes
        (e.g. Tailwind) resolve in the export."""
        return export.to_html(
            self,
            path,
            custom_css=custom_css,
            animation_progress=animation_progress,
        )

    def html(
        self,
        path: Optional[str | PathLike[str]] = None,
        *,
        custom_css: Optional[str] = None,
        animation_progress: Optional[float] = None,
    ) -> str:
        """Alias for ``to_html`` for component-style API symmetry."""
        return self.to_html(
            path,
            custom_css=custom_css,
            animation_progress=animation_progress,
        )

    def _repr_html_(self) -> str:
        """Notebook HTML repr isolated from the host document's styles."""
        return export.notebook_iframe(self.to_html(), width=self.width, height=self.height)

    def to_svg(
        self,
        path: Optional[str | PathLike[str]] = None,
        *,
        width: Optional[int] = None,
        height: Optional[int] = None,
    ) -> str:
        """Static SVG (_svg.py): a pure-Python render of the same decimated
        payload the browser client consumes — resolution-independent, tiny
        (screen-bounded regardless of source size), and dependency-free.
        `width`/`height` override the figure's pixel size."""
        from . import _svg

        return _svg.to_svg(self, path, width=width, height=height)

    def to_png(
        self,
        path: Optional[str] = None,
        *,
        width: Optional[int] = None,
        height: Optional[int] = None,
        scale: float = 2.0,
        engine: export.Engine = export.Engine.default,
        optimize: bool = False,
        custom_css: Optional[str] = None,
        sandbox: bool = True,
        gl: str = "software",
    ) -> bytes:
        """Static PNG (export.py). `engine=Engine.default` paints the
        decimated payload with the built-in Rust rasterizer — no browser,
        millisecond export. `optimize=True` uses the slower size-oriented
        indexed encoder. `engine=Engine.chromium` screenshots the standalone
        HTML with an automatically discovered installed browser for browser
        CSS/WebGL fidelity (see export.find_browser); `gl` selects its WebGL
        backend — "software" (default, deterministic SwiftShader) or
        "hardware" (real GPU). `custom_css` is Chromium-only and injects an
        author stylesheet into the captured document."""
        return export.to_png(
            self,
            path,
            width=width,
            height=height,
            scale=scale,
            engine=engine,
            optimize=optimize,
            custom_css=custom_css,
            sandbox=sandbox,
            gl=gl,
        )

    def to_image(
        self,
        format: str = "png",
        *,
        width: Optional[int] = None,
        height: Optional[int] = None,
        scale: float = 2.0,
        background: Optional[str] = None,
        engine: export.Engine | str = export.Engine.auto,
        quality: Optional[int] = None,
        optimize: bool = False,
        custom_css: Optional[str] = None,
        sandbox: bool = True,
        gl: str = "software",
    ) -> bytes:
        """Unified static export: PNG/JPEG/WebP/SVG/PDF bytes (export.py).

        `engine=Engine.auto` is deterministic — the browser-free native path
        for every format, Chromium only when `custom_css` needs a real CSS
        engine. See `export.to_image` for the format, quality, and background
        policies."""
        return export.to_image(
            self,
            format,
            width=width,
            height=height,
            scale=scale,
            background=background,
            engine=engine,
            quality=quality,
            optimize=optimize,
            custom_css=custom_css,
            sandbox=sandbox,
            gl=gl,
        )

    def write_image(
        self,
        path: str | PathLike[str],
        *,
        format: Optional[str] = None,
        width: Optional[int] = None,
        height: Optional[int] = None,
        scale: float = 2.0,
        background: Optional[str] = None,
        engine: export.Engine | str = export.Engine.auto,
        quality: Optional[int] = None,
        optimize: bool = False,
        custom_css: Optional[str] = None,
        sandbox: bool = True,
        gl: str = "software",
    ) -> bytes:
        """Atomic file export with extension-inferred format (export.py):
        .png/.jpg/.jpeg/.webp/.svg/.pdf, plus .html routing to `to_html`."""
        return export.write_image(
            self,
            path,
            format=format,
            width=width,
            height=height,
            scale=scale,
            background=background,
            engine=engine,
            quality=quality,
            optimize=optimize,
            custom_css=custom_css,
            sandbox=sandbox,
            gl=gl,
        )

    def memory_report(self) -> dict[str, Any]:
        """Every byte class itemized; if it isn't in the report it isn't real."""
        from . import interaction  # method-local: no load-time cycle

        spec, blob = self.build_payload()
        report = self.store.memory_report()
        channel_arrays: list[np.ndarray] = []
        store_arrays = [column.values for column in self.store.columns]
        seen_channels: set[tuple[int, int]] = set()
        for trace in self.traces:
            for channel in (trace.color_ch, trace.size_ch):
                if channel is None:
                    continue
                values = (
                    getattr(channel, "codes", None)
                    if channel.mode == "categorical"
                    else channel.values
                )
                if values is None:
                    continue
                capacity = getattr(channel, "_buffer", None)
                arrays = [capacity if capacity is not None else values]
                counts = getattr(channel, "counts", None)
                if counts is not None:
                    arrays.append(counts)
                for array in arrays:
                    key = (int(array.__array_interface__["data"][0]), int(array.nbytes))
                    if key in seen_channels or any(
                        np.shares_memory(array, item) for item in store_arrays
                    ):
                        continue
                    seen_channels.add(key)
                    channel_arrays.append(array)
        report["channel_bytes"] = int(sum(array.nbytes for array in channel_arrays))
        report["transport_bytes_first_paint"] = len(blob)
        n_total = sum(t.n_points for t in self.traces) or 1
        report["transport_bytes_per_point"] = len(blob) / n_total
        report["pyramid_bytes"] = interaction.pyramid_report_bytes(self)
        report["bin_color_bytes"] = interaction.bin_color_cache_bytes(self)
        report["legend_vis_cache_bytes"] = interaction.legend_vis_cache_bytes(self)
        # Capacity, not live length: a streamed column's growth-buffer slack is
        # resident RAM (§27), and equals `canonical_bytes` when nothing appended.
        report["resident_array_bytes"] = (
            report["canonical_capacity_bytes"]
            + report["channel_bytes"]
            + report["pyramid_bytes"]
            + report["bin_color_bytes"]
            + report["legend_vis_cache_bytes"]
        )
        report["backend"] = kernels.BACKEND
        return report

    @staticmethod
    def _optional_state_style(
        value: Optional[dict[str, Any]], label: str
    ) -> dict[str, str | int | float]:
        if value is None:
            return {}
        return Figure._style_mapping(value, label)


# The AnnotationsMixin methods (in `_annotations.py`) and the mark
# implementations (in `marks.py`) carry `-> "Figure"` / `self: "Figure"`
# annotations; expose the concrete class in those modules so
# `typing.get_type_hints` resolves it at runtime without a load-time cycle.
_annotations.Figure = Figure
_marks.Figure = Figure

# The bound mark methods report Figure-owned identity in tracebacks and docs
# even though the function objects live in the declarative core.
for _name in (
    "line",
    "area",
    "error_band",
    "errorbar",
    "scatter",
    "histogram",
    "hist",
    "box",
    "violin",
    "ecdf",
    "hexbin",
    "contour",
    "step",
    "stairs",
    "stem",
    "bar",
    "column",
    "heatmap",
):
    getattr(_marks, _name).__qualname__ = f"Figure.{_name}"
del _name
