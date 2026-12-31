"""Returned handles: the mutation surface of matplotlib's artist model.

A handle wraps the *declarative spec entry* an Axes call appended — mutating
it (``set_ydata``, ``set_color``, ``remove``) edits the spec and invalidates
the Axes' cached chart, so the next render/export rebuilds. This covers the
dominant mutation idioms without reproducing matplotlib's artist graph.
"""

from __future__ import annotations

import warnings
from collections.abc import Iterator, Sequence
from operator import index as operator_index
from typing import Any, Optional, cast

import numpy as np

from ._colors import resolve_color, resolve_rgba_array, scalar_float
from ._rc import rcParams
from ._transforms import Bbox, IdentityTransform
from ._translate import (
    LINESTYLE_TO_DASH,
    MPL_DASH_PATTERN,
    check_unsupported,
    line_kwargs,
    not_implemented,
    strip_artist_noops,
)


class _PatchFacade:
    """Stable facecolor facade for the figure and axes background patches."""

    def __init__(self, owner: Any) -> None:
        self._owner = owner

    def set_facecolor(self, color: Any) -> None:
        self._owner.set_facecolor(color)

    set_fc = set_facecolor

    def get_facecolor(self) -> Any:
        return self._owner.get_facecolor()


def unit_converted_values(values: Any) -> Any:
    """Datetime-like values in the engine's converted unit — f64 ms since
    epoch (columns.py); every other dtype is already its own converted form."""
    from xy.columns import _datetime_to_float_ms, _is_datetime_object_array

    array = np.asanyarray(values)
    if np.issubdtype(array.dtype, np.datetime64) or _is_datetime_object_array(array.reshape(-1)):
        converted, _ = _datetime_to_float_ms(array, 0)
        return converted
    return values


def _set_entry_clim(artist: "Artist", vmin: Any = None, vmax: Any = None) -> None:
    """Set a mappable entry's color domain, autoscaling any side left as None."""
    if vmax is None and isinstance(vmin, (tuple, list)):
        vmin, vmax = vmin
    entry = artist._entry
    if vmin is None or vmax is None:
        kwargs = entry.get("kwargs", {})
        values = entry.get("source_z", kwargs.get("color", entry.get("z")))
        try:
            numeric = np.asarray(values, dtype=np.float64)
            finite = numeric[np.isfinite(numeric)]
        except (TypeError, ValueError):
            finite = np.asarray([], dtype=np.float64)
        fallback = (
            float(finite.min()) if finite.size else 0.0,
            float(finite.max()) if finite.size else 1.0,
        )
        current = entry.get("kwargs", {}).get("domain", fallback)
        vmin = current[0] if vmin is None else vmin
        vmax = current[1] if vmax is None else vmax
    domain = (float(vmin), float(vmax))
    entry["kwargs"]["domain"] = domain
    axes = artist._axes
    # A live colorbar derived from this mappable tracks the new limits, as in
    # matplotlib where the colorbar shares the mappable's norm.
    if getattr(axes, "_colorbar_source", None) is entry and axes._colorbar is not None:
        axes._colorbar["domain"] = [domain[0], domain[1]]
    artist._touch()


class Artist:
    def __init__(self, axes: Any, entry: dict[str, Any]) -> None:
        self._axes = axes
        self._entry = entry  # the mutable spec dict the Axes rendered from
        self._visible = True
        self._visible_opacity = float(entry.get("kwargs", {}).get("opacity", 1.0))
        self._zorder = float(entry.get("_zorder", 0.0))
        self._clip_on = bool(entry.get("kwargs", {}).get("clip_on", True))
        self._transform: Any = axes.transData if axes is not None else IdentityTransform()
        self._rasterized = False
        if axes is not None:
            axes._register_artist(self)

    def _touch(self) -> None:
        if self._axes is not None:  # legend proxies (Line2D([0], [0], ...)) own no axes
            self._axes._invalidate()

    def _companion_entries(self) -> list[dict[str, Any]]:
        """Extra spec entries this one handle stands for, beside ``_entry``.

        Matplotlib artists that xy has to emit as several marks (a patch's
        fill and its outline) hang the rest here, so the mutations that mean
        "the whole artist" — visibility, alpha, color, transform, zorder,
        removal — move all of them rather than only the first.
        """
        return []

    def _owned_entries(self) -> list[dict[str, Any]]:
        companions = [e for e in self._companion_entries() if e is not self._entry]
        return [self._entry, *companions]

    def remove(self) -> None:
        self._axes._remove_entry(self._entry)
        self._axes._unregister_artist(self)

    def set_label(self, label: str) -> None:
        self._entry["kwargs"]["name"] = str(label)
        self._touch()

    def get_label(self) -> Optional[str]:
        return self._entry["kwargs"].get("name")

    def set_alpha(self, alpha: float) -> None:
        self._visible_opacity = float(alpha)
        if self._visible:
            for entry in self._owned_entries():
                entry["kwargs"]["opacity"] = float(alpha)
        self._touch()

    def get_alpha(self) -> Any:
        if not self._visible:
            return self._visible_opacity
        return self._entry["kwargs"].get("opacity")

    def set_visible(self, visible: bool) -> None:
        visible = bool(visible)
        if visible == self._visible:
            return
        if not visible:
            self._visible_opacity = float(self._entry["kwargs"].get("opacity", 1.0))
        self._visible = visible
        for entry in self._owned_entries():
            entry["kwargs"]["opacity"] = self._visible_opacity if visible else 0.0
        self._touch()

    def get_visible(self) -> bool:
        return self._visible

    def set_zorder(self, level: float) -> None:
        self._zorder = float(level)
        self._entry["_zorder"] = self._zorder
        host = self._axes._y2_of or self._axes
        host._entries.sort(key=lambda item: float(item.get("_zorder", 0.0)))
        self._touch()

    def get_zorder(self) -> float:
        return self._zorder

    def set_clip_on(self, enabled: bool) -> None:
        if not enabled:
            raise NotImplementedError(
                f"{type(self).__name__} unclipped rendering is not supported by xy.pyplot"
            )
        self._clip_on = bool(enabled)
        self._touch()

    def get_clip_on(self) -> bool:
        return self._clip_on

    def set_clip_path(self, path: Any) -> None:
        raise NotImplementedError(
            f"{type(self).__name__} clip paths are not supported; image clip paths are supported"
        )

    def get_clip_path(self) -> Any:
        return self._entry.get("clip_path")

    def set_transform(self, transform: Any) -> None:
        if not hasattr(transform, "transform"):
            raise TypeError("transform must provide a transform(xy) method")
        coordinate_space = getattr(transform, "coordinate_space", "data")
        if coordinate_space != "data" or not hasattr(self._transform, "inverted"):
            raise NotImplementedError(
                f"{type(self).__name__} requires an invertible data-coordinate transform"
            )
        if hasattr(transform, "inverted"):
            try:
                transform.inverted()  # a singular matrix must fail this call,
            except np.linalg.LinAlgError as error:  # not the next set_transform
                raise ValueError("set_transform() requires an invertible transform") from error
        old_inverse = self._transform.inverted()

        def convert(x: Any, y: Any) -> tuple[np.ndarray, np.ndarray]:
            xa, ya = np.broadcast_arrays(x, y)
            points = np.column_stack((xa.ravel(), ya.ravel()))
            made = np.asarray(transform.transform(old_inverse.transform(points)), dtype=float)
            return made[:, 0].reshape(xa.shape), made[:, 1].reshape(ya.shape)

        def move(entry: dict[str, Any]) -> None:
            if "x" in entry and "y" in entry:
                entry["x"], entry["y"] = convert(entry["x"], entry["y"])
                return
            if entry.get("kind") != "@mark":
                raise NotImplementedError(
                    f"{type(self).__name__} transform is not supported for this geometry"
                )
            factory = entry.get("factory")
            pairs = {
                "segments": ((0, 1), (2, 3)),
                "triangle_mesh": ((0, 1), (2, 3), (4, 5)),
                "step": ((0, 1),),
                "stem": ((0, 1),),
                "errorbar": ((0, 1),),
            }.get(factory)
            if pairs is None:
                raise NotImplementedError(
                    f"{type(self).__name__} transform is not supported for {factory!r} geometry"
                )
            args = list(entry["args"])
            for x_index, y_index in pairs:
                args[x_index], args[y_index] = convert(args[x_index], args[y_index])
            entry["args"] = tuple(args)

        # A ``Line2D`` lists its marker overlay among its companions, so the
        # two sources are merged by identity: each mark moves exactly once.
        moved: list[dict[str, Any]] = []
        for entry in (self._entry, *self._companion_entries(), *self._marker_entries()):
            if any(entry is seen for seen in moved):
                continue
            moved.append(entry)
            move(entry)
        self._transform = transform
        self._touch()

    def get_transform(self) -> Any:
        return self._transform

    def set_rasterized(self, rasterized: bool) -> None:
        if rasterized:
            raise NotImplementedError(
                f"{type(self).__name__} selective rasterization is not supported by xy.pyplot; "
                "PNG export rasterizes everything already"
            )
        self._rasterized = bool(rasterized)

    def get_rasterized(self) -> bool:
        return self._rasterized

    def set_color(self, color: Any) -> None:
        # Matplotlib's Patch.set_color paints face and edge alike, so a handle
        # standing for both moves both.
        for entry in self._owned_entries():
            entry["kwargs"]["color"] = resolve_color(color)
        self._touch()

    def get_color(self) -> Any:
        return self._entry["kwargs"].get("color")

    def _marker_entries(self) -> list[dict[str, Any]]:
        """Return marker specs controlled by this matplotlib-style handle.

        ``plot(..., marker=...)`` is represented internally as a line entry
        followed by a scatter overlay.  Matplotlib exposes one ``Line2D`` for
        both, so visible marker mutations need to follow that adjacent overlay.
        Marker-only plots are already backed directly by a scatter entry.
        """

        if self._entry.get("kind") == "scatter":
            return [self._entry]
        if self._axes is None:  # legend proxy: its marker rides on the handle
            proxy_entry = getattr(self, "_proxy_marker_entry", None)
            return [proxy_entry] if proxy_entry is not None else []

        entries = getattr(self._axes, "_entries", [])
        try:
            index = next(i for i, entry in enumerate(entries) if entry is self._entry)
        except StopIteration:
            return []
        if index + 1 >= len(entries):
            return []

        candidate = entries[index + 1]
        if candidate.get("kind") != "scatter":
            return []
        kwargs = candidate.get("kwargs", {})
        if "symbol" not in kwargs:
            return []
        return [candidate]

    def set_markerfacecolor(self, color: Any) -> None:
        for entry in self._marker_entries():
            entry["kwargs"]["color"] = resolve_color(color)
        self._touch()

    set_mfc = set_markerfacecolor

    @staticmethod
    def _marker_in_points(entry: dict[str, Any]) -> bool:
        """True for a legend proxy's marker, which keeps Matplotlib point units.

        A plotted marker overlay holds output pixels (``size``/``stroke_width``)
        scaled at the owning figure's DPI; a proxy owns no axes, so its marker
        stays in points (``_mpl_marker_*_points``) until a legend attaches it.
        """
        return "_mpl_marker_size_points" in entry["kwargs"]

    def set_markeredgecolor(self, color: Any) -> None:
        for entry in self._marker_entries():
            style = entry["kwargs"]
            # The width authored for this entry survives an edge-color round
            # trip through "none": the reset removes the stroke, and a later
            # color restores that width, not the rc default.
            kept = self.__dict__.setdefault("_kept_edge_widths", {})
            if isinstance(color, str) and color.lower() == "none":
                style.pop("stroke", None)
                if self._marker_in_points(entry):
                    points = style.pop("_mpl_marker_stroke_points", None)
                    if points is not None:
                        kept[id(entry)] = float(points)
                    continue
                old_width = float(style.get("stroke_width", 0.0))
                if "stroke_width" in style:
                    kept[id(entry)] = old_width
                style.pop("stroke_width", None)
                style["size"] = max(0.0, float(style.get("size", 0.0)) - old_width)
            else:
                if self._marker_in_points(entry):
                    style.setdefault(
                        "_mpl_marker_stroke_points",
                        kept.pop(id(entry), float(rcParams["lines.markeredgewidth"])),
                    )
                elif "stroke_width" not in style:
                    width = kept.pop(
                        id(entry),
                        float(rcParams["lines.markeredgewidth"]) * self._axes._point_scale(),
                    )
                    style["stroke_width"] = width
                    style["size"] = float(style.get("size", 0.0)) + width
                style["stroke"] = resolve_color(color)
        self._touch()

    set_mec = set_markeredgecolor

    def set_markersize(self, size: Any) -> None:
        # Matplotlib specifies Line2D marker size in points; xy's scatter mark
        # consumes output-pixel diameters at the owning figure's DPI.
        for entry in self._marker_entries():
            if self._marker_in_points(entry):
                entry["kwargs"]["_mpl_marker_size_points"] = float(size)
                continue
            stroke_width = float(entry["kwargs"].get("stroke_width", 0.0))
            entry["kwargs"]["size"] = float(size) * self._axes._point_scale() + stroke_width
        self._touch()

    set_ms = set_markersize


def _line_proxy_entries(
    xdata: Any, ydata: Any, kwargs: dict[str, Any]
) -> tuple[dict[str, Any], Optional[dict[str, Any]], bool]:
    """Spec entries plus the ``visible`` flag for a ``Line2D(xdata, ydata, **style)`` proxy.

    The proxy never renders; ``legend(handles=...)`` freezes it into a swatch
    through the same ``_legend_item_from_entry`` path plotted lines use, so
    the style vocabulary here mirrors ``Axes.plot``. Point-unit sizes stay in
    points (``_mpl_*_points``) because the owning figure's DPI is only known
    when the legend attaches.
    """
    kwargs = dict(kwargs)
    visible = strip_artist_noops(kwargs)
    marker = kwargs.pop("marker", None)
    markersize = kwargs.pop("markersize", kwargs.pop("ms", None))
    markerfacecolor = kwargs.pop("markerfacecolor", kwargs.pop("mfc", None))
    markeredgecolor = kwargs.pop("markeredgecolor", kwargs.pop("mec", None))
    markeredgewidth = kwargs.pop("markeredgewidth", kwargs.pop("mew", None))
    style = line_kwargs(kwargs)
    check_unsupported(kwargs, "Line2D()")
    color = style.get("color") or resolve_color(rcParams["lines.color"])
    width = float(style.get("width", rcParams["lines.linewidth"]))
    opacity = float(style.get("opacity", 1.0))
    linestyle = style.get("linestyle")
    dash_name = LINESTYLE_TO_DASH.get(linestyle) if linestyle is not None else None
    dash_points: Optional[list[float]] = None
    if style.get("dash") is not None:
        dash_points = [float(value) for value in style["dash"]]
    elif dash_name not in (None, "none"):
        dash_points = list(MPL_DASH_PATTERN[dash_name])
    marker_entry: Optional[dict[str, Any]] = None
    if marker is not None and str(marker).lower() != "none":
        from ._markers import marker_render_spec

        edge_visible = not (isinstance(markeredgecolor, str) and markeredgecolor.lower() == "none")
        marker_kwargs: dict[str, Any] = {
            "color": (
                resolve_color(markerfacecolor) if markerfacecolor not in (None, "auto") else color
            ),
            "opacity": opacity,
            **marker_render_spec(marker),
            "_mpl_marker_size_points": float(
                rcParams["lines.markersize"] if markersize is None else markersize
            ),
        }
        if edge_visible:
            marker_kwargs["stroke"] = (
                resolve_color(markeredgecolor) if markeredgecolor not in (None, "auto") else color
            )
            marker_kwargs["_mpl_marker_stroke_points"] = float(
                rcParams["lines.markeredgewidth"] if markeredgewidth is None else markeredgewidth
            )
        marker_entry = {"kind": "scatter", "x": xdata, "y": ydata, "kwargs": marker_kwargs}
    line_kw: dict[str, Any] = {"color": color, "width": width, "opacity": opacity}
    if style.get("name") is not None:
        line_kw["name"] = style["name"]
    if dash_points:
        line_kw["_mpl_dash_points"] = dash_points
    if dash_name == "none" and marker_entry is not None:
        # Marker-only proxy (``linestyle="none", marker="o"``): the swatch is
        # the marker itself, exactly as a marker-only ``plot`` is a scatter.
        marker_entry["kwargs"]["name"] = line_kw.get("name")
        return marker_entry, None, visible
    line_entry = {"kind": "line", "x": xdata, "y": ydata, "kwargs": line_kw, "_proxy": True}
    return line_entry, marker_entry, visible


class Line2D(Artist):
    """Handle for plt.plot lines (and their marker overlays).

    Also constructible the Matplotlib way — ``Line2D([0], [0], color="r",
    linestyle="--", marker="o", label="fit")`` — as a legend proxy artist. A
    proxy owns no axes and draws nothing; ``legend(handles=[...])`` freezes
    its style into a swatch exactly as it does for a plotted line.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self._proxy_marker_entry: Optional[dict[str, Any]] = None
        if len(args) == 2 and isinstance(args[1], dict) and not kwargs:
            super().__init__(args[0], args[1])  # (axes, entry): a plotted line
            return
        if len(args) != 2:
            raise TypeError("Line2D(xdata, ydata, **style) requires x and y data")
        entry, self._proxy_marker_entry, visible = _line_proxy_entries(args[0], args[1], kwargs)
        super().__init__(None, entry)
        if not visible:
            self.set_visible(False)

    def _companion_entries(self) -> list[dict[str, Any]]:
        # The marker overlay of ``plot(..., marker=)`` (or a proxy's marker) is
        # part of the same Matplotlib Line2D: visibility, alpha, and transform
        # mutations must move it too, not only the line.
        return [entry for entry in self._marker_entries() if entry is not self._entry]

    @staticmethod
    def _segment_args_from_xy(x: Any, y: Any) -> tuple[Any, Any, Any, Any]:
        xv, yv = np.asarray(x), np.asarray(y)
        try:
            finite_pairs = np.isfinite(xv.astype(np.float64)) & np.isfinite(yv.astype(np.float64))
        except (TypeError, ValueError):
            finite_pairs = np.ones(len(xv), dtype=bool)
        keep = finite_pairs[:-1] & finite_pairs[1:]
        return xv[:-1][keep], yv[:-1][keep], xv[1:][keep], yv[1:][keep]

    @staticmethod
    def _same_data(left: Any, right: Any) -> bool:
        try:
            return bool(np.array_equal(np.asarray(left), np.asarray(right), equal_nan=True))
        except TypeError:
            return bool(
                np.array_equal(np.asarray(left, dtype=object), np.asarray(right, dtype=object))
            )

    def _sync_marker_data(self, key: str, old_value: Any, value: Any) -> None:
        for entry in self._marker_entries():
            if key not in entry:
                continue
            if self._same_data(entry[key], old_value):
                entry[key] = value

    def _set_xy(self, index: int, value: Any) -> None:
        key = "x" if index == 0 else "y"
        if self._entry["kind"] == "@mark" and self._entry.get("factory") == "step":
            old_value = self._entry.get(key)
            args = list(self._entry["args"])
            args[index] = value
            self._entry["args"] = tuple(args)
            self._entry[key] = value
            self._sync_marker_data(key, old_value, value)
            return
        if key not in self._entry:
            raise NotImplementedError(
                f"set_{key}data is not supported for Line2D handles without retained data"
            )
        old_value = self._entry[key]
        self._entry[key] = value
        if self._entry["kind"] == "@mark" and self._entry.get("factory") == "segments":
            self._entry["args"] = self._segment_args_from_xy(self._entry["x"], self._entry["y"])
        self._sync_marker_data(key, old_value, value)

    def set_data(self, x: Any, y: Any) -> None:
        self._set_xy(0, x)
        self._set_xy(1, y)
        self._touch()

    def set_xdata(self, x: Any) -> None:
        self._set_xy(0, x)
        self._touch()

    def set_ydata(self, y: Any) -> None:
        self._set_xy(1, y)
        self._touch()

    def get_xdata(self, orig: bool = True) -> Any:
        # orig=False asks for matplotlib's unit-converted floats.
        data = self._entry["x"]
        return data if orig else unit_converted_values(data)

    def get_ydata(self, orig: bool = True) -> Any:
        data = self._entry["y"]
        return data if orig else unit_converted_values(data)

    def set_linewidth(self, w: float) -> None:
        self._entry["kwargs"]["width"] = float(w)
        self._touch()

    set_lw = set_linewidth

    def set_dashes(self, sequence: Any) -> None:
        self._entry["kwargs"]["dash"] = self._axes._mpl_dash(
            [float(value) for value in sequence],
            self._entry["kwargs"].get("width", 1.5),
        )
        self._touch()

    def set_dash_capstyle(self, style: Any) -> None:
        value = str(style)
        if value != "round":
            raise NotImplementedError(
                "xy.pyplot's renderers currently support only round dash cap mutation"
            )
        self._entry["kwargs"]["dash_capstyle"] = value
        self._touch()

    def get_dash_capstyle(self) -> str:
        return str(self._entry["kwargs"].get("dash_capstyle", "round"))

    def set_solid_capstyle(self, style: Any) -> None:
        raise NotImplementedError("xy.pyplot does not support solid cap style mutation")

    def set_gapcolor(self, color: Any) -> None:
        from ._translate import resolve_color

        if color is None:
            self._entry["kwargs"].pop("_gapcolor", None)
        else:
            self._entry["kwargs"]["_gapcolor"] = resolve_color(color)
        self._touch()

    def get_gapcolor(self) -> Any:
        return self._entry["kwargs"].get("_gapcolor")


class _LegendElementHandle:
    """Synthetic collection handle used only to build explicit legend items."""

    def __init__(self, entry: dict[str, Any]) -> None:
        self._entry = entry


class PathCollection(Artist):
    """Handle for plt.scatter marks."""

    def get_array(self) -> Any:
        return self._entry.get("source_array", self._entry.get("kwargs", {}).get("color"))

    def get_offsets(self) -> Any:
        return np.column_stack((self._entry.get("x", []), self._entry.get("y", [])))

    def set_offsets(self, xy: Any) -> None:
        import numpy as np

        arr = np.asarray(xy, dtype=np.float64)
        self._entry["x"] = arr[:, 0]
        self._entry["y"] = arr[:, 1]
        self._touch()

    def _count(self) -> int:
        return len(np.asarray(self._entry.get("x", [])).reshape(-1))

    def get_facecolors(self) -> np.ndarray:
        return resolve_rgba_array(
            self._entry["kwargs"].get("color", "transparent"),
            self._count(),
            "collection facecolors",
        )

    get_facecolor = get_facecolors

    def set_facecolors(self, colors: Any) -> None:
        self._entry["kwargs"]["color"] = resolve_rgba_array(
            colors, self._count(), "collection facecolors"
        )
        self._touch()

    set_facecolor = set_facecolors

    def get_edgecolors(self) -> np.ndarray:
        stroke = self._entry["kwargs"].get("stroke", self._entry["kwargs"].get("color"))
        return resolve_rgba_array(stroke, self._count(), "collection edgecolors")

    get_edgecolor = get_edgecolors

    def set_edgecolors(self, colors: Any) -> None:
        self._entry["kwargs"]["stroke"] = resolve_rgba_array(
            colors, self._count(), "collection edgecolors"
        )
        self._touch()

    set_edgecolor = set_edgecolors

    def set_alpha(self, alpha: Any) -> None:
        if alpha is None:
            self._entry["kwargs"].pop("_artist_alpha", None)
        elif np.isscalar(alpha):
            self._entry["kwargs"]["_artist_alpha"] = scalar_float(alpha)
        else:
            values = np.asarray(alpha, dtype=np.float64).reshape(-1)
            if len(values) != self._count():
                raise ValueError(
                    f"collection alpha must have length {self._count()}, got {len(values)}"
                )
            self._entry["kwargs"]["_artist_alpha"] = values
        self._touch()

    def get_alpha(self) -> Any:
        return self._entry["kwargs"].get("_artist_alpha")

    def set_linewidths(self, widths: Any) -> None:
        values = np.asarray(widths, dtype=np.float64)
        scaled = values * self._axes._point_scale()
        self._entry["kwargs"]["stroke_width"] = (
            float(scaled) if scaled.ndim == 0 else scaled.reshape(-1)
        )
        self._touch()

    set_linewidth = set_linewidths

    def get_linewidths(self) -> np.ndarray:
        return np.atleast_1d(
            np.asarray(self._entry["kwargs"].get("stroke_width", 0.0), dtype=np.float64)
        )

    get_linewidth = get_linewidths

    def set_sizes(self, sizes: Any, dpi: Any = 72.0) -> None:
        del dpi  # compat-noop: xy sizes use the owning figure DPI
        from ._translate import marker_size_to_scatter_size

        self._entry["source_sizes"] = np.asarray(sizes, dtype=np.float64).reshape(-1)
        self._entry["kwargs"]["size"] = marker_size_to_scatter_size(
            sizes,
            default=6.0 * self._axes._point_scale(),
            point_scale=self._axes._point_scale(),
        )
        self._touch()

    def get_sizes(self) -> np.ndarray:
        if "source_sizes" in self._entry:
            return np.atleast_1d(np.asarray(self._entry["source_sizes"], dtype=np.float64))
        sizes = np.asarray(self._entry["kwargs"].get("size", 0.0), dtype=np.float64)
        return np.atleast_1d(sizes**2)

    def legend_elements(
        self, prop: str = "colors", num: Any = "auto", **kwargs: Any
    ) -> tuple[list[Any], list[str]]:
        if prop not in {"colors", "sizes"}:
            raise ValueError("prop must be 'colors' or 'sizes'")
        func = kwargs.pop("func", lambda value: value)
        fmt = kwargs.pop("fmt", None)
        alpha = kwargs.pop("alpha", self.get_alpha())
        color_override = kwargs.pop("color", None)
        values = self.get_sizes() if prop == "sizes" else self.get_array()
        try:
            array = np.asarray(values, dtype=np.float64).reshape(-1)
        except (TypeError, ValueError):
            array = np.asarray([], dtype=np.float64)
        unique = np.unique(array[np.isfinite(array)])
        if not unique.size:
            return [], []
        transformed = np.asarray(func(unique), dtype=np.float64)
        auto = isinstance(num, str) and num == "auto"
        if num is None or (auto and len(unique) <= 9):
            chosen = unique
            label_values = transformed
        elif not np.isscalar(num):
            label_values = np.asarray(num, dtype=np.float64).reshape(-1)
            chosen = np.interp(label_values, transformed, unique)
        else:
            from ._ticker import MaxNLocator

            count = 9 if num == "auto" else max(1, int(cast(Any, num)))
            ticks = MaxNLocator(count).tick_values(
                float(transformed.min()), float(transformed.max())
            )
            label_values = ticks[(ticks >= transformed.min()) & (ticks <= transformed.max())]
            chosen = np.interp(label_values, transformed, unique)
        base = self._entry.get("kwargs", {})
        lo, hi = self._entry.get("kwargs", {}).get(
            "domain", (float(unique.min()), float(unique.max()))
        )
        handles = []
        for value in chosen:
            handle_kwargs = {
                "symbol": base.get("symbol", "circle"),
                "stroke": base.get("stroke"),
                "stroke_width": base.get("stroke_width", 0.0),
                "opacity": 1.0 if alpha is None else float(alpha),
            }
            if prop == "sizes":
                from ._translate import marker_size_to_scatter_size

                handle_kwargs["size"] = marker_size_to_scatter_size(
                    float(value), point_scale=self._axes._point_scale()
                )
                handle_kwargs["color"] = resolve_color(
                    color_override
                    if color_override is not None
                    else base.get("color")
                    if isinstance(base.get("color"), str)
                    else "#1f77b4"
                )
            else:
                normalized = 0.5 if hi == lo else (float(value) - lo) / (hi - lo)
                handle_kwargs["color"] = resolve_color(self.cmap(normalized))
            handles.append(_LegendElementHandle({"kind": "scatter", "kwargs": handle_kwargs}))

        def format_label(value: float) -> str:
            if callable(fmt):
                return str(fmt(value))
            if isinstance(fmt, str):
                return fmt.format(x=value)
            return f"{value:g}"

        return handles, [format_label(float(value)) for value in label_values]

    @property
    def cmap(self) -> Any:
        from . import _colors

        return _colors.Cmap(self._entry["kwargs"].get("colormap", "viridis"))

    def set_clim(self, vmin: Any = None, vmax: Any = None) -> None:
        _set_entry_clim(self, vmin, vmax)

    def get_cmap(self) -> Any:
        return self.cmap


class AxesImage(Artist):
    """Image handle with the scalar-mappable surface used by gallery helpers."""

    @property
    def axes(self) -> Any:
        return self._axes

    def get_array(self) -> Any:
        return self._entry.get("source_z", self._entry["z"])

    def get_cmap(self) -> Any:
        from ._colors import Cmap

        return Cmap(self._entry["kwargs"].get("colormap", "viridis"))

    def get_extent(self) -> tuple[float, float, float, float]:
        if "extent" in self._entry:
            return tuple(self._entry["extent"])
        z = np.asarray(self._entry["z"])
        x = self._entry["kwargs"].get("x")
        y = self._entry["kwargs"].get("y")
        if x is None or y is None:
            return (-0.5, z.shape[1] - 0.5, -0.5, z.shape[0] - 0.5)
        xv, yv = np.asarray(x, dtype=float), np.asarray(y, dtype=float)
        dx = (xv[-1] - xv[0]) / max(1, len(xv) - 1) / 2
        dy = (yv[-1] - yv[0]) / max(1, len(yv) - 1) / 2
        return (float(xv[0] - dx), float(xv[-1] + dx), float(yv[0] - dy), float(yv[-1] + dy))

    def set_data(self, *args: Any) -> None:
        import numpy as np

        if len(args) == 1:
            self._axes._set_axes_image_data(self, args[0])
        elif len(args) == 3:
            x, y, z = args
            self._axes._set_axes_image_data(self, z)
            self._entry["kwargs"]["x"] = np.asarray(x).copy()
            self._entry["kwargs"]["y"] = np.asarray(y).copy()
            # `_set_axes_image_data` copied the replacement artist's extent,
            # which was prepared from the old imshow state.  The 3-argument
            # form supplies new coordinate centers, so invalidate that cached
            # box and materialize the bounds derived from the new x/y arrays.
            self._entry.pop("extent", None)
            self._entry["extent"] = self.get_extent()
        else:
            raise TypeError("set_data expects image data or x, y, image data")
        self._touch()

    def set_clip_path(self, path: Any) -> None:
        self._entry["clip_path"] = path
        grid = np.asarray(self._entry["z"])
        rows, cols = grid.shape[:2]
        left, right, bottom, top = self.get_extent()
        xs = np.linspace(
            left + (right - left) / (2 * cols), right - (right - left) / (2 * cols), cols
        )
        ys = np.linspace(
            bottom + (top - bottom) / (2 * rows), top - (top - bottom) / (2 * rows), rows
        )
        xx, yy = np.meshgrid(xs, ys)
        if hasattr(path, "center") and hasattr(path, "radius"):
            cx, cy = path.center
            mask = (xx - float(cx)) ** 2 + (yy - float(cy)) ** 2 <= float(path.radius) ** 2
        elif hasattr(path, "get_path"):
            points = np.column_stack((xx.reshape(-1), yy.reshape(-1)))
            mask = path.get_path().contains_points(points).reshape(rows, cols)
        else:
            self._touch()
            return
        if grid.ndim == 3:
            rgba = np.asarray(grid, dtype=np.float64)
            if np.nanmax(rgba[..., :3]) > 1.0:
                rgba[..., :3] /= 255.0
            if rgba.shape[-1] == 3:
                rgba = np.dstack((rgba, np.ones((rows, cols), dtype=float)))
            rgba[..., 3] *= mask
            self._entry["z"] = rgba
        else:
            self._entry["z"] = np.where(mask, grid, np.nan)
        self._touch()

    def set_transform(self, transform: Any) -> None:
        self._transform = transform
        self._entry["transform"] = transform
        if not hasattr(transform, "transform") or not hasattr(transform, "inverted"):
            self._touch()
            return
        grid = np.asarray(self._entry["z"])
        rows, cols = grid.shape[:2]
        left, right, bottom, top = self.get_extent()
        corners = np.asarray([[left, bottom], [right, bottom], [right, top], [left, top]])
        transformed = np.asarray(transform.transform(corners), dtype=float)
        x0, y0 = np.min(transformed, axis=0)
        x1, y1 = np.max(transformed, axis=0)
        out_cols = max(2, cols)
        out_rows = max(2, rows)
        xs = np.linspace(x0, x1, out_cols)
        ys = np.linspace(y0, y1, out_rows)
        xx, yy = np.meshgrid(xs, ys)
        source = np.asarray(
            transform.inverted().transform(np.column_stack((xx.reshape(-1), yy.reshape(-1))))
        )
        col = np.rint((source[:, 0] - left) / (right - left) * (cols - 1)).astype(int)
        row = np.rint((source[:, 1] - bottom) / (top - bottom) * (rows - 1)).astype(int)
        valid = (col >= 0) & (col < cols) & (row >= 0) & (row < rows)
        if grid.ndim == 2:
            warped = np.full((out_rows, out_cols), np.nan, dtype=float)
            warped.reshape(-1)[valid] = grid[row[valid], col[valid]]
            # Scalar heatmaps encode missing values through a quantized scalar
            # texture, where NaN cannot carry alpha reliably.  Convert the
            # transformed result to RGBA so pixels outside the transformed
            # image are genuinely transparent rather than a black rectangle.
            from xy._svg import _lut

            finite = warped[np.isfinite(warped)]
            domain = self._entry["kwargs"].get("domain")
            if domain is None:
                lo = float(finite.min()) if finite.size else 0.0
                hi = float(finite.max()) if finite.size else 1.0
            else:
                lo, hi = map(float, domain)
            normalized = np.clip((warped - lo) / ((hi - lo) or 1.0), 0.0, 1.0)
            rgb = _lut(
                self._entry["kwargs"].get("colormap", "viridis"),
                np.nan_to_num(normalized, nan=0.0).reshape(-1),
            ).reshape(warped.shape + (3,))
            warped = np.dstack((rgb / 255.0, np.isfinite(warped).astype(np.float64)))
        else:
            channels = grid.shape[-1]
            warped = np.zeros((out_rows, out_cols, max(4, channels)), dtype=float)
            if channels == 3:
                warped[..., 3] = 0.0
            warped.reshape(-1, warped.shape[-1])[valid, :channels] = grid[row[valid], col[valid]]
            if channels == 3:
                warped.reshape(-1, 4)[valid, 3] = 1.0
        self._entry["z"] = warped
        self._entry["kwargs"]["x"] = xs
        self._entry["kwargs"]["y"] = ys
        self._axes._aspect_bounds = (float(x0), float(x1), float(y0), float(y1))
        self._touch()

    def set_clim(self, vmin: Any = None, vmax: Any = None) -> None:
        _set_entry_clim(self, vmin, vmax)

    def norm(self, value: Any) -> Any:
        import numpy as np

        data = np.asarray(self._entry["z"], dtype=np.float64)
        domain = self._entry["kwargs"].get("domain")
        lo, hi = domain if domain is not None else (np.nanmin(data), np.nanmax(data))
        return np.clip((np.asarray(value) - lo) / ((hi - lo) or 1.0), 0.0, 1.0)


class BarContainer(Artist):
    """Handle for plt.bar/barh groups."""

    def __init__(self, axes: Any, entry: dict[str, Any]) -> None:
        super().__init__(axes, entry)
        self.datavalues = entry.get("y")
        self.orientation = entry.get("kwargs", {}).get("orientation", "vertical")
        self.errorbar = None
        count = np.asarray(entry.get("y", [])).reshape(-1).size
        # A categorical bar chart can contain thousands of bars while most
        # callers never inspect its Matplotlib-compatible patch handles.
        # Keep those indexed views lazy so the batched trace stays O(1) in
        # Python objects on the chart-build hot path.
        self.patches = _BarPatchViews(self, count)
        axes._register_container(self)

    def __len__(self) -> int:
        return len(self.patches)

    def __iter__(self) -> Iterator["BarPatch"]:
        return iter(self.patches)

    def __getitem__(self, index: int | slice) -> Any:
        return self.patches[index]

    def set_alpha(self, alpha: Any) -> None:
        if alpha is None:
            self._entry["kwargs"].pop("_artist_alpha", None)
        else:
            self._entry["kwargs"]["_artist_alpha"] = (
                scalar_float(alpha) if np.isscalar(alpha) else np.asarray(alpha, dtype=np.float64)
            )
        self._touch()

    def get_alpha(self) -> Any:
        return self._entry["kwargs"].get("_artist_alpha")

    def remove(self) -> None:
        super().remove()
        self._axes._unregister_container(self)

    @property
    def position_centers(self) -> Any:
        return self._entry.get("x")

    @property
    def bottoms(self) -> Any:
        import numpy as np

        values = np.asarray(self.datavalues, dtype=np.float64)
        base = self._entry.get("kwargs", {}).get("base", 0.0)
        return np.broadcast_to(np.asarray(base, dtype=np.float64), values.shape)

    @property
    def tops(self) -> Any:
        import numpy as np

        return self.bottoms + np.asarray(self.datavalues, dtype=np.float64)


class _BarPatchViews:
    """Stable list-like bar patch views, materialized only when inspected."""

    def __init__(self, container: BarContainer, count: int) -> None:
        self._container = container
        self._count = count
        self._cache: dict[int, "BarPatch"] = {}

    def __len__(self) -> int:
        return self._count

    def _get(self, index: int) -> "BarPatch":
        resolved = operator_index(index)
        if resolved < 0:
            resolved += self._count
        if resolved < 0 or resolved >= self._count:
            raise IndexError("bar patch index out of range")
        patch = self._cache.get(resolved)
        if patch is None:
            patch = BarPatch(self._container, resolved)
            self._cache[resolved] = patch
        return patch

    def __getitem__(self, index: int | slice) -> "BarPatch" | list["BarPatch"]:
        if isinstance(index, slice):
            return [self._get(item) for item in range(*index.indices(self._count))]
        return self._get(index)

    def __iter__(self) -> Iterator["BarPatch"]:
        return (self._get(index) for index in range(self._count))


class BarPatch:
    """One indexed view over a batched bar trace."""

    def __init__(self, container: BarContainer, index: int) -> None:
        self._container = container
        self._entry = container._entry
        self._index = index

    def _count(self) -> int:
        return len(self._container)

    def _paint(self, key: str, fallback: Any) -> np.ndarray:
        return resolve_rgba_array(
            self._entry["kwargs"].get(key, fallback), self._count(), f"bar {key}"
        )

    def set_facecolor(self, color: Any) -> None:
        values = self._paint("color", "transparent")
        values[self._index] = resolve_rgba_array(color, 1, "bar facecolor")[0]
        self._entry["kwargs"]["color"] = values
        self._container._touch()

    set_fc = set_facecolor

    def get_facecolor(self) -> tuple[float, float, float, float]:
        return tuple(self._paint("color", "transparent")[self._index])

    def set_edgecolor(self, color: Any) -> None:
        values = self._paint("stroke", self._entry["kwargs"].get("color", "transparent"))
        values[self._index] = resolve_rgba_array(color, 1, "bar edgecolor")[0]
        self._entry["kwargs"]["stroke"] = values
        self._container._touch()

    set_ec = set_edgecolor

    def get_edgecolor(self) -> tuple[float, float, float, float]:
        fallback = self._entry["kwargs"].get("color", "transparent")
        return tuple(self._paint("stroke", fallback)[self._index])

    def set_alpha(self, alpha: Optional[float]) -> None:
        current = self._entry["kwargs"].get("_artist_alpha")
        if current is None or np.isscalar(current):
            initial = -1.0 if current is None else scalar_float(current)
            values = np.full(self._count(), initial, dtype=np.float64)
        else:
            values = np.asarray(current, dtype=np.float64).copy()
        values[self._index] = -1.0 if alpha is None else float(alpha)
        self._entry["kwargs"]["_artist_alpha"] = values
        self._container._touch()

    def get_alpha(self) -> Optional[float]:
        current = self._entry["kwargs"].get("_artist_alpha")
        if current is None:
            return None
        value = (
            scalar_float(current)
            if np.isscalar(current)
            else float(np.asarray(current)[self._index])
        )
        return None if value < 0.0 else value

    def set_linewidth(self, width: float) -> None:
        current = self._entry["kwargs"].get("stroke_width", 0.0)
        values = (
            np.full(self._count(), scalar_float(current), dtype=np.float64)
            if np.isscalar(current)
            else np.asarray(current, dtype=np.float64).copy()
        )
        values[self._index] = float(width)
        self._entry["kwargs"]["stroke_width"] = values
        self._container._touch()

    set_lw = set_linewidth

    def get_linewidth(self) -> float:
        current = self._entry["kwargs"].get("stroke_width", 0.0)
        return (
            scalar_float(current)
            if np.isscalar(current)
            else float(np.asarray(current)[self._index])
        )

    def _geometry(self) -> tuple[float, float, float, float]:
        """Matplotlib's Rectangle ``(x, y, width, height)`` for this bar.

        Data space, so the ``ax.text(r.get_x() + r.get_width() / 2,
        r.get_height(), ...)`` labeling idiom lands on the bar. Category
        positions resolve through the axes' category order (0, 1, 2, ...),
        as Matplotlib's category converter does.
        """
        kw = self._entry["kwargs"]
        orientation = kw.get("orientation", "vertical")
        raw_center = np.asarray(self._entry.get("x", ())).reshape(-1)[self._index]
        try:
            center = float(np.asarray(unit_converted_values([raw_center]), dtype=np.float64)[0])
        except (TypeError, ValueError):
            axis = "x" if orientation == "vertical" else "y"
            center = self._container._axes._categorical_position(axis, raw_center)
        values = np.asarray(self._entry.get("y", ()), dtype=np.float64).reshape(-1)
        value = float(values[self._index])
        base = float(
            np.broadcast_to(np.asarray(kw.get("base", 0.0), dtype=np.float64), values.shape)[
                self._index
            ]
        )
        thickness = float(
            np.broadcast_to(np.asarray(kw.get("width", 0.8), dtype=np.float64), values.shape)[
                self._index
            ]
        )
        if orientation == "vertical":
            return (center - thickness / 2.0, base, thickness, value)
        return (base, center - thickness / 2.0, value, thickness)

    def get_x(self) -> float:
        return self._geometry()[0]

    def get_y(self) -> float:
        return self._geometry()[1]

    def get_width(self) -> float:
        return self._geometry()[2]

    def get_height(self) -> float:
        return self._geometry()[3]

    def get_xy(self) -> tuple[float, float]:
        x, y, _w, _h = self._geometry()
        return (x, y)

    def get_center(self) -> tuple[float, float]:
        x, y, w, h = self._geometry()
        return (x + w / 2.0, y + h / 2.0)

    def get_bbox(self) -> Bbox:
        return Bbox.from_bounds(*self._geometry())

    def get_label(self) -> Any:
        labels = self._entry.get("patch_labels")
        if labels is not None:
            return labels[self._index]
        return self._entry["kwargs"].get("name")


class StepPatch(Artist):
    """Handle for ``stairs`` output backed by a compact core stairs mark."""

    def get_data(self) -> tuple[Any, Any, Any]:
        return (
            self._entry["values"],
            self._entry.get("edges"),
            self._entry["kwargs"].get("base", self._entry.get("baseline", 0.0)),
        )


class Patch(Artist):
    """Handle for ``add_patch`` output, owning the outline marks beside the fill.

    A patch can reach the spec as several marks — one fill per ring and one
    outline per ring — so every mutation that means "the whole patch" runs
    over `_companion_entries` rather than over `_entry` alone. Without that,
    `set_visible(False)` would hide the body and leave the outline drawn.
    """

    def __init__(
        self,
        axes: Any = None,
        entry: dict[str, Any] | None = None,
        outline_entries: list[dict[str, Any]] | None = None,
        **style: Any,
    ) -> None:
        if entry is None:
            # Matplotlib's constructor form — ``Patch(facecolor="r",
            # label="area")`` — builds a legend proxy that owns no axes.
            if axes is not None or outline_entries is not None:
                raise TypeError("Patch(**style) proxies take keyword styling only")
            entry = _patch_proxy_entry(style, "Patch()")
        elif style:
            raise TypeError(f"Patch() got unexpected keyword argument {next(iter(style))!r}")
        visible = bool(entry.pop("_proxy_visible", True))
        super().__init__(axes, entry)
        self._outline_entries = list(outline_entries or [])
        if not visible:
            self.set_visible(False)

    def _companion_entries(self) -> list[dict[str, Any]]:
        return self._outline_entries

    # -- Matplotlib patch property surface (legend proxies and add_patch ducks)

    def get_facecolor(self) -> Any:
        return self._entry["kwargs"].get("color", "none")

    def get_edgecolor(self) -> Any:
        return self._entry["kwargs"].get("stroke", "none")

    def get_linewidth(self) -> float:
        return float(self._entry["kwargs"].get("stroke_width", 0.0))

    def get_fill(self) -> bool:
        face = self._entry["kwargs"].get("color")
        return face is not None and str(face).lower() not in ("none", "transparent")

    def get_hatch(self) -> Any:
        return self._entry["kwargs"].get("hatch")

    def remove(self) -> None:
        for entry in self._outline_entries:
            self._axes._remove_entry(entry)
        self._outline_entries.clear()
        super().remove()

    def set_zorder(self, level: float) -> None:
        for entry in self._outline_entries:
            entry["_zorder"] = float(level)
        super().set_zorder(level)


def _patch_proxy_entry(style: dict[str, Any], where: str) -> dict[str, Any]:
    """Spec entry for a ``Patch``/``Rectangle`` legend proxy, in bar-swatch shape."""
    kwargs = dict(style)
    visible = strip_artist_noops(kwargs)
    color = kwargs.pop("color", None)
    facecolor = kwargs.pop("facecolor", kwargs.pop("fc", None))
    edgecolor = kwargs.pop("edgecolor", kwargs.pop("ec", None))
    linewidth = kwargs.pop("linewidth", kwargs.pop("lw", None))
    alpha = kwargs.pop("alpha", None)
    label = kwargs.pop("label", None)
    hatch = kwargs.pop("hatch", None)
    fill = kwargs.pop("fill", True)
    linestyle = kwargs.pop("linestyle", kwargs.pop("ls", None))
    check_unsupported(kwargs, where)
    if linestyle is not None and LINESTYLE_TO_DASH.get(linestyle) not in (None, "none"):
        raise not_implemented(f"{where[:-2]}(linestyle={linestyle!r})", "a solid outline")
    if color is not None:
        facecolor = color if facecolor is None else facecolor
        edgecolor = color if edgecolor is None else edgecolor

    def paint(value: Any, default: Any) -> Optional[str]:
        if value is None:
            value = default
        if value is None or (isinstance(value, str) and value.lower() == "none"):
            return None
        return resolve_color(value)

    face = paint(facecolor, rcParams["patch.facecolor"]) if fill else None
    edge = paint(edgecolor, None)
    entry_kwargs: dict[str, Any] = {
        "color": face if face is not None else "transparent",
        "opacity": 1.0 if alpha is None else float(alpha),
    }
    if label is not None:
        entry_kwargs["name"] = str(label)
    if edge is not None:
        entry_kwargs["stroke"] = edge
        entry_kwargs["stroke_width"] = float(
            rcParams["patch.linewidth"] if linewidth is None else linewidth
        )
    if hatch:
        entry_kwargs["hatch"] = str(hatch)
    # Consumed by Patch.__init__, which owns the handle that can be hidden.
    return {"kind": "bar", "kwargs": entry_kwargs, "_proxy": True, "_proxy_visible": visible}


class Rectangle(Patch):
    """``Rectangle((x, y), width, height, **style)``: a legend proxy that also
    quacks like a Matplotlib rectangle for ``add_patch`` (``get_x`` and co.).

    ``angle`` other than 0 is rejected rather than drawn unrotated.
    """

    def __init__(
        self, xy: Any, width: float, height: float, *, angle: float = 0.0, **style: Any
    ) -> None:
        if float(angle) != 0.0:
            raise not_implemented("Rectangle(angle=...)", "an unrotated rectangle")
        self._xy = (float(xy[0]), float(xy[1]))
        self._width = float(width)
        self._height = float(height)
        super().__init__(None, _patch_proxy_entry(style, "Rectangle()"))

    def get_x(self) -> float:
        return self._xy[0]

    def get_y(self) -> float:
        return self._xy[1]

    def get_xy(self) -> tuple[float, float]:
        return self._xy

    def get_width(self) -> float:
        return self._width

    def get_height(self) -> float:
        return self._height

    def get_bbox(self) -> Bbox:
        return Bbox.from_bounds(self._xy[0], self._xy[1], self._width, self._height)

    def set_xy(self, xy: Any) -> None:
        self._xy = (float(xy[0]), float(xy[1]))

    def set_width(self, width: float) -> None:
        self._width = float(width)

    def set_height(self, height: float) -> None:
        self._height = float(height)


class StemContainer:
    """Small tuple-compatible analogue of matplotlib's StemContainer."""

    def __init__(
        self,
        markerline: Artist,
        stemlines: Optional[Artist] = None,
        baseline: Optional[Artist] = None,
    ) -> None:
        # Older callers supplied one compact artist for all three handles.
        # Keep that form working while allowing the pyplot stem adapter to
        # expose independently mutable marker, stem, and baseline artists.
        self.markerline = markerline
        self.stemlines = markerline if stemlines is None else stemlines
        self.baseline = markerline if baseline is None else baseline
        markerline._axes._register_container(self)

    def __iter__(self) -> Iterator[Any]:
        return iter((self.markerline, self.stemlines, self.baseline))

    def remove(self) -> None:
        axes = self.markerline._axes
        seen: set[int] = set()
        for artist in (self.markerline, self.stemlines, self.baseline):
            if id(artist) in seen:
                continue
            seen.add(id(artist))
            artist.remove()
        axes._unregister_container(self)


class ErrorbarContainer:
    """Tuple-compatible errorbar handle without reproducing mpl's artist graph."""

    def __init__(
        self,
        artist: Artist,
        data_line: Optional[Line2D] = None,
        cap_artists: Sequence[Artist] = (),
    ) -> None:
        self.lines = (data_line, tuple(cap_artists), (artist,))
        self.has_xerr = artist._entry["kwargs"].get("xerr") is not None
        self.has_yerr = artist._entry["kwargs"].get("yerr") is not None
        self._artist = artist
        self._cap_artists = tuple(cap_artists)
        artist._axes._register_container(self)

    def __iter__(self) -> Iterator[Any]:
        return iter(self.lines)

    def get_label(self) -> Any:
        return self._artist._entry.get(
            "_mpl_container_label",
            self._artist._entry["kwargs"].get("name"),
        )

    def set_label(self, value: Any) -> None:
        label = None if value is None else str(value)
        self._artist._entry["_mpl_container_label"] = label
        self._artist._entry["kwargs"]["name"] = (
            None if label is None or label.startswith("_") else label
        )
        self._artist._touch()

    def remove(self) -> None:
        axes = self._artist._axes
        for child in (*self._cap_artists, self._artist):
            child.remove()
        if self.lines[0] is not None:
            self.lines[0].remove()
        axes._unregister_container(self)


class ContourSet(Artist):
    """Contour result exposing the commonly inspected compatibility fields."""

    @property
    def levels(self) -> Any:
        return self._entry.get("levels", self._entry["kwargs"].get("levels"))

    @property
    def cmap(self) -> Any:
        from ._colors import Cmap, resolve_rgba

        contour = self

        class BoundContourCmap(Cmap):
            """Colormap facade whose extended listed colors remain live."""

            def _set_extreme(self, end: int, color: object, alpha: object) -> None:
                table = contour._entry["kwargs"].get("color")
                if isinstance(table, str) or table is None:
                    return
                values = np.asarray(table, dtype=np.float64)
                if values.ndim != 2 or values.shape[1] != 4 or not len(values):
                    return
                rgba = resolve_rgba(color if alpha is None else (color, alpha))
                updated = values.copy()
                updated[end] = rgba
                contour._entry["kwargs"]["color"] = updated
                contour._touch()

            def set_under(self, color: object = "transparent", alpha: object = None) -> None:
                super().set_under(color, alpha)
                if contour._entry["kwargs"].get("extend") in ("min", "both"):
                    self._set_extreme(0, color, alpha)

            def set_over(self, color: object = "transparent", alpha: object = None) -> None:
                super().set_over(color, alpha)
                if contour._entry["kwargs"].get("extend") in ("max", "both"):
                    self._set_extreme(-1, color, alpha)

        return BoundContourCmap(self._entry["kwargs"].get("colormap", "viridis"))

    def set(self, **kwargs: Any) -> "ContourSet":
        path_effects = kwargs.pop("path_effects", None)
        if path_effects:
            effect = next(
                (item for item in path_effects if "TickedStroke" in type(item).__name__),
                None,
            )
            if effect is not None:
                from xy import kernels

                z = np.asarray(self._entry["args"][0], dtype=np.float64)
                x = self._entry["kwargs"].get("x")
                y = self._entry["kwargs"].get("y")
                x = np.arange(z.shape[1], dtype=float) if x is None else np.asarray(x, dtype=float)
                y = np.arange(z.shape[0], dtype=float) if y is None else np.asarray(y, dtype=float)
                levels = np.asarray(self._entry["kwargs"].get("levels"), dtype=np.float64)
                x0, x1, y0, y1, _ = kernels.marching_squares(z, x, y, levels)
                stride = max(1, int(round(float(getattr(effect, "_spacing", 10.0)) / 3.0)))
                choose = np.arange(len(x0)) % stride == 0
                x0, x1, y0, y1 = (values[choose] for values in (x0, x1, y0, y1))
                dx, dy = x1 - x0, y1 - y0
                magnitude = np.hypot(dx, dy)
                valid = magnitude > 0
                dx, dy, magnitude = dx[valid], dy[valid], magnitude[valid]
                mx, my = (x0[valid] + x1[valid]) * 0.5, (y0[valid] + y1[valid]) * 0.5
                angle = np.deg2rad(float(getattr(effect, "_angle", 45.0)))
                ux, uy = dx / magnitude, dy / magnitude
                tx = ux * np.cos(angle) - uy * np.sin(angle)
                ty = ux * np.sin(angle) + uy * np.cos(angle)
                spacing = min(
                    np.nanmedian(np.abs(np.diff(x))) if len(x) > 1 else 1.0,
                    np.nanmedian(np.abs(np.diff(y))) if len(y) > 1 else 1.0,
                )
                length = spacing * float(getattr(effect, "_length", 1.4)) * 3.0
                self._axes._add(
                    "@mark",
                    {
                        "factory": "segments",
                        "args": (mx, my, mx + tx * length, my + ty * length),
                        "kwargs": {
                            "color": self._entry["kwargs"].get("color", "#222222"),
                            "width": self._entry["kwargs"].get("width", 1.1),
                            "opacity": self._entry["kwargs"].get("opacity", 1.0),
                        },
                    },
                )
        if "linewidth" in kwargs:
            self.set_linewidth(kwargs.pop("linewidth"))
        self._touch()
        return self

    def get_linewidth(self) -> list[float]:
        authored = self._entry.get(
            "source_linewidths",
            np.asarray(self._entry["kwargs"].get("width", 1.1), dtype=float)
            / self._axes._point_scale(),
        )
        return np.asarray(authored, dtype=float).reshape(-1).tolist()

    def set_linewidth(self, width: Any) -> None:
        values = np.asarray(width, dtype=float).reshape(-1)
        if not len(values) or not np.isfinite(values).all() or np.any(values <= 0):
            raise ValueError("contour linewidth must contain positive finite values")
        authored: Any = float(values[0]) if len(values) == 1 else values
        rendered = values * self._axes._point_scale()
        self._entry["source_linewidths"] = authored
        self._entry["kwargs"]["width"] = float(rendered[0]) if len(rendered) == 1 else rendered
        self._touch()

    def set_linestyle(self, style: Any) -> None:
        self._entry["linestyle"] = style
        self._touch()

    def legend_elements(self, **kwargs: Any) -> tuple[list[Any], list[str]]:
        """Return independent legend proxies for every line or filled band.

        Matplotlib deliberately returns lightweight ``Line2D``/``Rectangle``
        artists here, not the contour collection itself.  Keeping that
        distinction is important for hatched contour legends: each band needs
        its own color and hatch even though all bands belong to one mark.
        """
        variable_name = kwargs.pop("variable_name", "x")
        formatter = kwargs.pop("str_format", str)
        if kwargs:
            raise TypeError(
                f"legend_elements() got an unexpected keyword argument {next(iter(kwargs))!r}"
            )
        levels = np.asarray(self.levels).reshape(-1)
        entry = self._entry
        mark_kwargs = entry.get("kwargs", {})
        filled = bool(mark_kwargs.get("filled", False))
        if not filled:
            widths = np.asarray(mark_kwargs.get("width", 1.1), dtype=float).reshape(-1)
            colors = _contour_legend_colors(entry, len(levels))
            artists = [
                _LegendProxy(
                    {
                        "kind": "line",
                        "kwargs": {
                            "color": colors[index],
                            "width": float(widths[index % len(widths)]),
                            "opacity": mark_kwargs.get("opacity", 1.0),
                        },
                    }
                )
                for index in range(len(levels))
            ]
            labels = [f"${variable_name} = {formatter(float(level))}$" for level in levels]
            return artists, labels

        extend = entry.get("extend") or mark_kwargs.get("extend") or "neither"
        private_levels = levels.tolist()
        if extend in ("min", "both"):
            private_levels.insert(0, -1e250)
        if extend in ("max", "both"):
            private_levels.append(1e250)
        lowers = np.asarray(private_levels[:-1], dtype=float)
        uppers = np.asarray(private_levels[1:], dtype=float)
        source = np.asarray(entry.get("source_z", []), dtype=float)
        finite = source[np.isfinite(source)]
        if len(lowers) and finite.size and float(finite.min()) == float(lowers[0]):
            lowers = lowers.copy()
            lowers[0] -= 1.0
        n_bands = len(lowers)
        colors = _contour_legend_colors(entry, n_bands)
        hatches = entry.get("hatches") or [None]
        artists = [
            _LegendProxy(
                {
                    "kind": "bar",
                    "kwargs": {
                        "color": colors[index],
                        "opacity": mark_kwargs.get("opacity", 1.0),
                        "hatch": hatches[index % len(hatches)],
                    },
                }
            )
            for index in range(n_bands)
        ]
        labels: list[str] = []
        for index, (lower, upper) in enumerate(zip(lowers, uppers, strict=True)):
            lower_text, upper_text = formatter(float(lower)), formatter(float(upper))
            if index == 0 and extend in ("min", "both"):
                labels.append(f"${variable_name} <= {lower_text}s$")
            elif index == n_bands - 1 and extend in ("max", "both"):
                labels.append(f"${variable_name} > {upper_text}s$")
            else:
                labels.append(f"${lower_text} < {variable_name} <= {upper_text}$")
        return artists, labels


class _LegendProxy:
    """Unregistered artist-like handle used by ``ContourSet.legend_elements``."""

    def __init__(self, entry: dict[str, Any]) -> None:
        self._entry = entry


class _LegendFrame:
    """Mutable facade over the frame options owned by one shim legend."""

    def __init__(self, legend: "Legend") -> None:
        self._legend = legend

    def set_facecolor(self, color: Any) -> None:
        self._legend._set_frame_option("facecolor", color)

    set_fc = set_facecolor

    def get_facecolor(self) -> Any:
        return self._legend._frame_style().get("background")

    def set_edgecolor(self, color: Any) -> None:
        self._legend._set_frame_option("edgecolor", color)

    set_ec = set_edgecolor

    def get_edgecolor(self) -> Any:
        return self._legend._frame_style().get("borderColor")

    def set_alpha(self, alpha: float | None) -> None:
        self._legend._set_frame_option("framealpha", alpha)

    def get_alpha(self) -> Any:
        return self._legend._frame_style().get("--xy-legend-frame-alpha")

    def set_visible(self, visible: bool) -> None:
        self._legend._set_frame_option("frameon", bool(visible))

    def get_visible(self) -> bool:
        return bool(self._legend._kwargs.get("frameon", rcParams["legend.frameon"]))


def _contour_legend_colors(entry: dict[str, Any], count: int) -> list[str]:
    """Resolve a contour's scalar/listed color channel to CSS proxy colors."""
    if count <= 0:
        return []
    kwargs = entry.get("kwargs", {})
    value = kwargs.get("color")
    if isinstance(value, str):
        return [value] * count
    if value is not None:
        array = np.asarray(value)
        if array.ndim == 1 and array.size in (3, 4):
            array = np.tile(array, (count, 1))
        if array.ndim == 2 and array.shape[1] in (3, 4) and len(array):
            if array.shape[1] == 3:
                array = np.column_stack((array, np.ones(len(array))))
            return [_rgba_css(array[index % len(array)]) for index in range(count)]
    from ._colors import Cmap

    rgba = np.asarray(Cmap(kwargs.get("colormap", "viridis"))((np.arange(count) + 0.5) / count))
    return [_rgba_css(row) for row in rgba]


def _rgba_css(value: Any) -> str:
    red, green, blue, alpha = np.clip(np.asarray(value, dtype=float), 0.0, 1.0)
    return f"rgba({round(255 * red)},{round(255 * green)},{round(255 * blue)},{float(alpha):g})"


class PolyCollection(Artist):
    """Generic collection handle used by adapter-composed chart families."""

    def __init__(
        self,
        axes: Any,
        entry: dict[str, Any],
        *,
        companion_entries: Optional[list[dict[str, Any]]] = None,
    ) -> None:
        super().__init__(axes, entry)
        self._polygon_entries = list(companion_entries or [])

    def _companion_entries(self) -> list[dict[str, Any]]:
        return self._polygon_entries

    def remove(self) -> None:
        for entry in self._polygon_entries:
            self._axes._remove_entry(entry)
        self._polygon_entries.clear()
        super().remove()

    def set_zorder(self, level: float) -> None:
        for entry in self._polygon_entries:
            entry["_zorder"] = float(level)
        super().set_zorder(level)

    def set_clim(self, vmin: Any = None, vmax: Any = None) -> None:
        _set_entry_clim(self, vmin, vmax)

    def set_rasterized(self, rasterized: bool) -> None:
        if self._entry.get("factory") == "heatmap" or self._entry.get("kind") == "heatmap":
            # Regular pcolormesh is already an image-backed mark in SVG/PDF
            # and a raster texture in HTML/PNG, so Matplotlib's selective
            # rasterization request is naturally satisfied.
            self._rasterized = bool(rasterized)
            self._touch()
            return
        super().set_rasterized(rasterized)

    def get_facecolors(self) -> np.ndarray:
        """Return the collection's constant face paint as one RGBA row."""
        return resolve_rgba_array(
            self._entry.get("kwargs", {}).get("color", "transparent"),
            1,
            "collection facecolors",
        )

    get_facecolor = get_facecolors

    def set_facecolors(self, colors: Any) -> None:
        """Set a constant face paint for a filled polygon collection."""
        rgba = resolve_rgba_array(colors, 1, "collection facecolors")[0]
        for entry in self._owned_entries():
            entry.setdefault("kwargs", {})["color"] = _rgba_css(rgba)
        self._touch()

    set_facecolor = set_facecolors

    def get_edgecolors(self) -> np.ndarray:
        """Return the collection's constant boundary paint as one RGBA row."""
        return resolve_rgba_array(
            self._entry.get("kwargs", {}).get("stroke", "transparent"),
            1,
            "collection edgecolors",
        )

    get_edgecolor = get_edgecolors

    def set_edgecolors(self, colors: Any) -> None:
        """Set a constant boundary paint for a filled polygon collection."""
        rgba = resolve_rgba_array(colors, 1, "collection edgecolors")[0]
        self._entry.setdefault("kwargs", {})["stroke"] = _rgba_css(rgba)
        self._touch()

    set_edgecolor = set_edgecolors

    def set_linewidths(self, widths: Any) -> None:
        """Set the polygon boundary width in Matplotlib linewidth units."""
        values = np.asarray(widths, dtype=np.float64).reshape(-1)
        if values.size != 1 or not np.isfinite(values[0]) or values[0] < 0.0:
            raise ValueError("collection linewidth must be one non-negative finite value")
        self._entry.setdefault("kwargs", {})["stroke_width"] = float(values[0])
        self._touch()

    set_linewidth = set_linewidths

    def get_linewidths(self) -> np.ndarray:
        return np.asarray(
            [self._entry.get("kwargs", {}).get("stroke_width", 0.0)],
            dtype=np.float64,
        )

    get_linewidth = get_linewidths


class Wedge(PolyCollection):
    """Pie wedge backed by a grouped subset of one native sector mesh."""

    def __init__(
        self,
        axes: Any,
        entry: dict[str, Any],
        outline_entry: dict[str, Any] | None = None,
        *,
        hatch_entry: dict[str, Any] | None = None,
        shadow_entries: list[dict[str, Any]] | None = None,
    ) -> None:
        super().__init__(axes, entry)
        self._outline_entry = outline_entry
        self._hatch_entry = hatch_entry
        self._shadow_entries = list(shadow_entries or [])

    def remove(self) -> None:
        for entry in self._shadow_entries:
            self._axes._remove_entry(entry)
        self._shadow_entries.clear()
        if self._hatch_entry is not None:
            self._axes._remove_entry(self._hatch_entry)
            self._hatch_entry = None
        if self._outline_entry is not None:
            self._axes._remove_entry(self._outline_entry)
            self._outline_entry = None
        super().remove()

    def set_zorder(self, level: float) -> None:
        for entry in self._shadow_entries:
            entry["_zorder"] = float(np.nextafter(float(level), -np.inf))
        if self._hatch_entry is not None:
            self._hatch_entry["_zorder"] = float(level)
        if self._outline_entry is not None:
            self._outline_entry["_zorder"] = float(level)
        super().set_zorder(level)

    @property
    def theta1(self) -> float:
        """Starting angle in degrees, matching Matplotlib's public geometry."""
        return float(self._entry["pie_theta1"])

    @property
    def theta2(self) -> float:
        """Ending angle in degrees, matching Matplotlib's public geometry."""
        return float(self._entry["pie_theta2"])


class PieContainer:
    """Matplotlib 3.11-compatible pie result with legacy tuple unpacking."""

    def __init__(
        self,
        wedges: list[Wedge],
        values: Any,
        normalize: bool,
        texts: list["Text"],
        autotexts: list["Text"],
    ) -> None:
        import numpy as np

        self.wedges = wedges
        # Matplotlib keeps the input dtype here.  In particular, integer pie
        # data must remain integers so pie_label("{absval:d}") is valid.
        self._values = np.asarray(values).copy()
        self.normalize = bool(normalize)
        self._texts: list[list[Text]] = [texts]
        if autotexts:
            self._texts.append(autotexts)

    @property
    def values(self) -> Any:
        result = self._values.copy()
        result.flags.writeable = False
        return result

    @property
    def fracs(self) -> Any:
        import numpy as np

        result = self._values / np.sum(self._values) if self.normalize else self._values.copy()
        result.flags.writeable = False
        return result

    @property
    def texts(self) -> list[list["Text"]]:
        return self._texts

    def add_texts(self, texts: list["Text"]) -> None:
        self._texts.append(texts)

    def remove(self) -> None:
        for wedge in self.wedges:
            wedge.remove()
        for group in self._texts:
            for item in group:
                item.remove()

    def __iter__(self) -> Iterator[list[Any]]:
        """Keep the pre-3.11 ``wedges, texts[, autotexts]`` idiom working."""
        yield self.wedges
        yield self._texts[0] if self._texts else []
        if len(self._texts) > 1:
            yield self._texts[1]


class GroupedBarReturn:
    """Provisional Matplotlib 3.11 grouped-bar result container."""

    def __init__(self, bar_containers: list[BarContainer]) -> None:
        self.bar_containers = bar_containers

    def remove(self) -> None:
        for container in self.bar_containers:
            container.remove()


class Table:
    """Composite table handle backed by generic mesh, segment, and text marks."""

    def __init__(self, artists: list[Artist], cells: dict[tuple[int, int], "Text"]) -> None:
        self._artists = artists
        self._cells = cells
        if artists:
            self._axes = artists[0]._axes
            self._axes._register_artist(self)

    def get_celld(self) -> dict[tuple[int, int], "Text"]:
        return dict(self._cells)

    def remove(self) -> None:
        for artist in self._artists:
            artist.remove()
        if hasattr(self, "_axes"):
            host = self._axes._y2_of or self._axes
            host._table_bottom_points = max(
                (
                    (float(entry["table_geometry"]["row_from_top"]) + 1.0)
                    * float(entry["table_geometry"]["row_height_points"])
                    + 1.0
                    for entry in host._entries
                    if entry.get("kind") == "@table_cell"
                    and entry.get("table_geometry", {}).get("row_height_points") is not None
                ),
                default=0.0,
            )
            self._axes._unregister_artist(self)


class Text(Artist):
    """Small mutable text handle for pie labels and percentage annotations."""

    def set_text(self, text: str) -> None:
        x, y, _old = self._entry["args"]
        self._entry["args"] = (x, y, str(text))
        self._touch()

    def get_text(self) -> str:
        return str(self._entry["args"][2])

    def get_window_extent(self, renderer: Any = None) -> Any:
        del renderer  # compat-noop: shim text extents are renderer-independent
        x, y, text = self._entry["args"]
        width = max(0.05, len(str(text)) * 0.018)
        return Bbox.from_bounds(float(x) - width / 2, float(y) - 0.04, width, 0.08)


class StreamplotSet:
    """Result container matching Matplotlib's ``lines``/``arrows`` surface."""

    def __init__(self, lines: PolyCollection, arrows: PolyCollection) -> None:
        self.lines = lines
        self.arrows = arrows


def _legend_item_from_entry(
    entry: dict[str, Any],
    label: Any,
    point_scale: float,
    marker_entry: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Freeze a plotted entry into a standalone legend swatch descriptor.

    The primary legend derives its swatches from trace names inside the render
    client; a manually built :class:`Legend` instead ships explicit items so it
    can show a *subset* of the handles under different labels. The item shape
    (``kind`` + ``style`` with color/width/dash/symbol) matches what every
    renderer already draws for a named trace, so line dashes and marker glyphs
    render identically.
    """
    kind = str(entry.get("_legend_kind", entry.get("kind", "line")))
    if kind.startswith("@"):  # generic marks (errorbar, vlines, …) → a line sample
        kind = "line"
    kw = entry.get("kwargs", {})
    style: dict[str, Any] = {}
    color = kw.get("color")
    if isinstance(color, str):
        style["color"] = color
    width = kw.get("width")
    if width is not None and kind in {"line", "segments", "step", "stairs", "errorbar"}:
        # Bar ``width`` is data-space rectangle geometry, not a stroke width.
        # Histograms with non-uniform bins therefore carry one width per bar.
        # Matplotlib's legend handler draws those as a filled patch and never
        # interprets the bin widths as line styling. Generic line collections
        # can also expose vector widths; their legend sample uses the first
        # linewidth, matching Matplotlib's collection handlers.
        widths = np.asarray(width, dtype=np.float64).reshape(-1)
        if widths.size:
            style["width"] = float(widths[0]) * point_scale
    opacity = kw.get("opacity")
    if opacity is not None:
        style["opacity"] = float(opacity)
    stroke = kw.get("stroke")
    if isinstance(stroke, str):
        style["stroke"] = stroke
    stroke_width = kw.get("stroke_width")
    if stroke_width is not None and np.isscalar(stroke_width):
        style["stroke_width"] = float(cast(Any, stroke_width))
    hatch = kw.get("hatch", entry.get("pie_hatch"))
    if hatch:
        style["hatch"] = str(hatch)
        style["hatch_color"] = str(kw.get("hatch_color", entry.get("pie_hatch_color", "#222222")))
    # Rule annotations keep renderer-specific geometry inside ``style`` while
    # ordinary line/step entries keep it at the top level. Accept both shapes
    # so explicit Legend handles preserve the plotted dash.
    dash = kw.get("dash", (kw.get("style") or {}).get("dash"))
    if isinstance(dash, str) and "," in dash:
        try:
            dash = [float(value.strip()) for value in dash.split(",")]
        except ValueError:
            dash = None
    if isinstance(dash, str) and dash not in ("", "none", "solid"):
        from .. import _validate

        try:
            resolved = _validate.dash(dash, "legend dash")
        except (ValueError, TypeError):
            resolved = None
        if resolved:
            style["dash"] = resolved
    elif isinstance(dash, (list, tuple)):
        style["dash"] = [float(v) for v in dash]
    gap_color = kw.get("_gapcolor")
    if isinstance(gap_color, str):
        style["legend_gap_color"] = gap_color
    # Legend proxies (``Line2D([0], [0], ...)``) keep point-unit styling until
    # a legend attaches them to a figure; scale it here like ``Axes._mpl_dash``
    # and ``plot`` do for plotted lines.
    dash_points = kw.get("_mpl_dash_points")
    if dash_points:
        width_points = float(kw.get("width", rcParams["lines.linewidth"]))
        style["dash"] = [round(float(v) * width_points * point_scale, 4) for v in dash_points]
    if kind == "scatter":
        size_points = kw.get("_mpl_marker_size_points")
        stroke_points = kw.get("_mpl_marker_stroke_points", 0.0)
        if size_points is not None:
            style["size"] = (float(size_points) + float(stroke_points)) * point_scale
            if stroke_points:
                style["stroke_width"] = float(stroke_points) * point_scale
    if marker_entry is not None:
        style["legend_marker"] = _legend_marker_style(marker_entry)
        marker_kw = marker_entry.get("kwargs") or {}
        marker_points = marker_kw.get("_mpl_marker_size_points")
        if marker_points is not None:
            stroke_points = float(marker_kw.get("_mpl_marker_stroke_points", 0.0))
            style["legend_marker"]["size"] = (float(marker_points) + stroke_points) * point_scale
            if stroke_points:
                style["legend_marker"]["stroke_width"] = stroke_points * point_scale
    if kind == "scatter":
        symbol = kw.get("symbol")
        if symbol:
            style["symbol"] = symbol
        for key in ("size", "stroke", "stroke_width"):
            if kw.get(key) is not None:
                style[key] = kw[key]
    elif kind not in {"line", "segments", "step", "stairs", "errorbar"}:
        for key in ("stroke", "stroke_width"):
            if kw.get(key) is not None:
                style[key] = kw[key]
    return {"name": str(label), "kind": kind, "style": style}


def _legend_marker_style(entry: dict[str, Any]) -> dict[str, Any]:
    """Freeze a pyplot marker overlay into a renderer-neutral legend marker."""
    kw = entry.get("kwargs") or {}
    marker: dict[str, Any] = {"symbol": str(kw.get("symbol", "circle"))}
    for source, target in (
        ("color", "color"),
        ("stroke", "stroke"),
        ("_marker_path", "marker_path"),
        ("_marker_glyph", "marker_glyph"),
    ):
        value = kw.get(source)
        if value is not None:
            marker[target] = value
    for key in ("size", "stroke_width"):
        value = kw.get(key)
        if value is not None and np.isscalar(value):
            marker[key] = float(cast(Any, value))
    return marker


class Legend:
    """A standalone legend artist, as ``matplotlib.legend.Legend``.

    Construct it with the parent axes plus explicit handles/labels, then attach
    it via ``ax.add_artist(leg)`` to render a *second* legend (e.g. one legend
    per group of lines) alongside the axes' own ``ax.legend()``.
    """

    def __init__(
        self, parent: Any, handles: Any, labels: Any, loc: Any = None, **kwargs: Any
    ) -> None:
        handles, labels = list(handles), list(labels)
        if len(handles) != len(labels):
            warnings.warn(
                f"Legend: mismatched number of handles ({len(handles)}) and "
                f"labels ({len(labels)}); the extras are ignored",
                stacklevel=2,
            )
        self._pairs: list[tuple[dict[str, Any], Any, Optional[dict[str, Any]]]] = []
        for handle, label in zip(handles, labels, strict=False):
            entry = getattr(handle, "_entry", None)
            if entry is None:
                # ErrorbarContainer exposes the bars through its private
                # compatibility artist rather than inheriting Artist itself.
                entry = getattr(getattr(handle, "_artist", None), "_entry", None)
            if entry is None:
                warnings.warn(
                    f"Legend does not support {type(handle).__name__} handles; "
                    f"dropping the entry for {label!r}",
                    stacklevel=2,
                )
                continue
            marker_entry = None
            if isinstance(handle, Line2D):
                marker_entries = handle._marker_entries()
                if marker_entries and marker_entries[0] is not entry:
                    marker_entry = marker_entries[0]
            self._pairs.append((entry, label, marker_entry))
        self._kwargs = dict(kwargs)
        if loc is not None:
            self._kwargs.setdefault("loc", loc)
        self._frame = _LegendFrame(self)
        self._attach(parent)

    def _attach(self, parent: Any) -> None:
        """(Re)freeze options and swatch scaling against *parent*'s figure state.

        ``Axes.add_artist`` calls this so a legend constructed against one axes
        but attached to another picks up the host's dpi/rcParams state rather
        than keeping the constructor's.
        """
        self._parent = parent
        self._options = parent._compose_legend_options(dict(self._kwargs))
        scale = parent._point_scale()
        self._items = [
            _legend_item_from_entry(entry, label, scale, marker_entry)
            for entry, label, marker_entry in self._pairs
        ]

    def _frame_style(self) -> dict[str, Any]:
        return self._options.get("style", {})

    def _set_frame_option(self, name: str, value: Any) -> None:
        self._kwargs[name] = value
        self._attach(self._parent)
        host = self._parent._y2_of or self._parent
        if host._legend_handle is self:
            host._legend_options = dict(self._options)
            if host._legend_items is not None:
                host._legend_items = list(self._items)
        host._invalidate()

    def get_frame(self) -> _LegendFrame:
        return self._frame

    def spec(self) -> dict[str, Any]:
        """The option dict plus explicit items, ready for the render payload."""
        options = dict(self._options)
        options["items"] = self._items
        return options
