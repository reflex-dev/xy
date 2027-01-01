"""The pyplot implicit-state machine: current figure, current axes.

matplotlib's Gcf reduced to what scripts observe: figure(n) creates or
activates, gcf/gca materialize on demand, close() forgets.
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any, Optional, Union

# Runtime import so `typing.get_type_hints(gca)` resolves; `_axes` never
# imports `_state`, so there is no cycle.
from ._axes import Axes
from ._mplfig import Figure
from ._rc import rcParams

if TYPE_CHECKING:
    from ._axes import Axes

# The last entry is the active figure. Closing it restores the previous one.
_figures: OrderedDict[int, Figure] = OrderedDict()


def figure(
    num: Optional[Union[int, str]] = None,
    figsize: Optional[tuple[float, float]] = None,
    dpi: Optional[float] = None,
    **kwargs: Any,
) -> Figure:
    """Create a new figure, or activate the one numbered/labeled ``num``.

    ``figsize`` is ``(width, height)`` in inches and ``dpi`` the dots
    per inch; on an existing figure they update it in place.
    ``facecolor`` and ``toolbar`` are also accepted. The figure becomes
    current (the target of `gcf`/`gca`). Use ``clear=True`` to reset
    an existing figure in place.
    """
    with _pending_figure(num, figsize, dpi, **kwargs) as fig:
        return fig


@contextmanager
def _pending_figure(
    num: Optional[Union[int, str]] = None,
    figsize: Optional[tuple[float, float]] = None,
    dpi: Optional[float] = None,
    **kwargs: Any,
) -> Iterator[Figure]:
    """Publish a figure only once its requested axes have been built."""
    toolbar = kwargs.pop("toolbar", None)
    layout = kwargs.pop("layout", None)
    clear = kwargs.pop("clear", False)
    if layout not in (None, "none", "tight", "constrained", "compressed"):
        raise ValueError(f"Invalid value for 'layout': {layout!r}")
    if num is None:
        num = max(_figures) + 1 if _figures else 1
    key = num if isinstance(num, int) else hash(num)
    fig = _figures.get(key)
    # Clearing replaces containers wholesale. Keep the previous ones alive
    # until subplot construction succeeds, without copying any artist data.
    previous = vars(fig).copy() if fig is not None and clear else None
    if fig is None:
        fig = Figure(
            key,
            figsize=figsize,
            dpi=dpi,
            facecolor=kwargs.get("facecolor", rcParams["figure.facecolor"]),
            toolbar=toolbar,
        )
        fig._label = "" if isinstance(num, int) else str(num)
    elif figsize is not None or dpi is not None or toolbar is not None:
        fig._figsize = figsize or fig._figsize
        fig._dpi = dpi or fig._dpi
        fig._toolbar = toolbar if toolbar is not None else fig._toolbar
        fig._invalidate()
    try:
        if previous is not None:
            fig._reset_contents()
        if (key not in _figures or clear) and layout not in (None, "none"):
            fig.tight_layout()
        yield fig
    except BaseException:
        if previous is not None:
            vars(fig).update(previous)
        raise
    if previous is not None:
        fig._detach_panels(previous["_axes"])
    _figures[key] = fig
    _figures.move_to_end(key)


def gcf() -> Figure:
    """The current figure, creating one if none exists."""
    return next(reversed(_figures.values())) if _figures else figure()


def gca() -> Axes:
    """The current axes of the current figure, creating both on demand."""
    return gcf().gca()


def sca(ax: Axes) -> None:
    """Make ``ax`` (and its figure) current."""
    fig = ax.get_figure(root=True)
    if fig is None or _figures.get(fig.number, fig) is not fig:
        raise ValueError("Axes is not attached to an active figure")
    fig.sca(ax)
    _figures[fig.number] = fig
    _figures.move_to_end(fig.number)


def close(target: Any = None) -> None:
    """Close a figure: the current one, a `Figure`, a num, or ``"all"``."""
    if target == "all":
        _figures.clear()
        return
    if target is None:
        if _figures:
            _figures.popitem()
        return
    elif isinstance(target, Figure):
        key = target.number
        if _figures.get(key) is not target:
            return
    else:
        key = target if isinstance(target, int) else hash(target)
    _figures.pop(key, None)


def fignums() -> list[int]:
    """The numbers of all open figures, sorted."""
    return sorted(key for key in _figures if isinstance(key, int))


def fignum_exists(num: Union[int, str]) -> bool:
    """Whether a figure with this number or label is open."""
    key = num if isinstance(num, int) else hash(num)
    return key in _figures


def figlabels() -> list[str]:
    return [
        getattr(_figures[key], "_label", "")
        for key in sorted(_figures)
        if getattr(_figures[key], "_label", "")
    ]


def all_figures() -> list[Figure]:
    figures = list(_figures.values())
    if figures:
        return figures
    # A few official gallery helpers (notably JoinStyle.demo/CapStyle.demo)
    # construct Matplotlib artists internally even after the pyplot import is
    # swapped.  When Matplotlib is already loaded, adapt those line/text-only
    # figures at this boundary so the strict gallery script still exports via xy.
    import sys

    mpl = sys.modules.get("matplotlib.pyplot")
    if mpl is None:
        return figures
    adapted: list[Figure] = []
    for number in mpl.get_fignums():
        source = mpl.figure(number)
        target = Figure(-int(number), figsize=tuple(source.get_size_inches()), dpi=source.dpi)
        target._ensure_grid(1, max(1, len(source.axes)))
        for index, source_axes in enumerate(source.axes):
            axes = target._axes_at(index)
            for line in source_axes.lines:
                marker = line.get_marker()
                axes.plot(
                    line.get_xdata(),
                    line.get_ydata(),
                    color=line.get_color(),
                    linewidth=line.get_linewidth(),
                    **({"marker": marker} if marker not in {None, "None", "none", ""} else {}),
                )
            for item in source_axes.texts:
                x, y = item.get_position()
                axes.text(x, y, item.get_text(), color=item.get_color())
            axes.set_xlim(source_axes.get_xlim())
            axes.set_ylim(source_axes.get_ylim())
            axes.set_title(source_axes.get_title())
        adapted.append(target)
    return adapted
