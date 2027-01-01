"""Generated API-reference sections for XY's public component factories."""

import inspect
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from functools import cache
from typing import Any

import reflex as rx
from reflex_site_shared.docs.markdown import render_inline_markdown

import reflex_xy
import xy
from xy.components import _POLAR_INERT_AXIS_KEYWORDS
from xy_docs.constants import PUBLIC_DOCS_URL

COMPONENT_API_METADATA_KEY = "components"
API_REFERENCE_HEADING = "API Reference"
_COMPONENT_API_NAMESPACES = {
    "reflex_xy": reflex_xy,
    "xy": xy,
}
_SHARED_CHART_PROPS = "Shared chart props"
_NON_ID_CHARACTER = re.compile(r"[^a-z0-9]+")

CHART_FACTORY_GROUPS = (
    (
        "Line and Area",
        (xy.line_chart, xy.area_chart, xy.step_chart, xy.stairs_chart),
    ),
    ("Scatter", (xy.scatter_chart,)),
    # The polar compositions are public factories like any other, so they belong
    # in the generated inventory. `pie_chart` is listed with them: without an
    # entry here the API reference implied the only way to draw a pie was to
    # hand-roll wedge bars — the exact thing the factory exists to replace.
    (
        "Polar",
        (
            xy.polar_chart,
            xy.radar_chart,
            xy.polar_bar_chart,
            xy.pie_chart,
            xy.wind_rose,
        ),
    ),
    ("Bar and Column", (xy.bar_chart, xy.column_chart)),
    (
        "Distributions",
        (
            xy.histogram_chart,
            xy.ecdf_chart,
            xy.box_chart,
            xy.violin_chart,
        ),
    ),
    (
        "Density and Grids",
        (xy.hexbin_chart, xy.heatmap_chart, xy.contour_chart),
    ),
    ("Uncertainty", (xy.error_band_chart, xy.errorbar_chart)),
    (
        "Specialized",
        (
            xy.stem_chart,
            xy.segments_chart,
            xy.links_chart,
            xy.sankey_chart,
            xy.funnel_chart,
            xy.triangle_mesh_chart,
        ),
    ),
    ("Annotations and Layers", (xy.chart,)),
    ("Facets", (xy.facet_chart,)),
)
_POLAR_FACTORIES = frozenset(dict(CHART_FACTORY_GROUPS)["Polar"])
_CHART_FACTORY_COMPONENTS = frozenset(
    factory for _group_name, factories in CHART_FACTORY_GROUPS for factory in factories
)
_FORWARDED_AXIS_COMPONENTS = {
    xy.theta_axis: xy.x_axis,
    xy.r_axis: xy.y_axis,
}
# `theta_axis`/`r_axis` forward `**props` to the Cartesian axis vocabulary, but
# they refuse the keywords no polar renderer implements. Angular `reverse` is
# also rejected at figure build in favor of `direction`; radial `reverse`
# remains supported. Documenting the forwarded signatures verbatim would
# re-advertise exactly those traps, so they are dropped from the relevant table.
_REFUSED_POLAR_AXIS_PARAMETERS = {
    xy.theta_axis: frozenset({*_POLAR_INERT_AXIS_KEYWORDS, "reverse"}),
    xy.r_axis: frozenset(_POLAR_INERT_AXIS_KEYWORDS),
}

MARKS = (
    xy.line,
    xy.scatter,
    xy.area,
    xy.bar,
    xy.column,
    xy.histogram,
    xy.box,
    xy.violin,
    xy.ecdf,
    xy.heatmap,
    xy.hexbin,
    xy.contour,
    xy.errorbar,
    xy.error_band,
    xy.step,
    xy.stairs,
    xy.stem,
    xy.segments,
    xy.links,
    xy.ribbon,
    xy.sankey,
    xy.funnel,
    xy.triangle_mesh,
)

AXES_AND_ANNOTATIONS = (
    xy.x_axis,
    xy.y_axis,
    xy.theta_axis,
    xy.r_axis,
    xy.vline,
    xy.hline,
    xy.x_band,
    xy.y_band,
    xy.threshold,
    xy.threshold_zone,
    xy.text,
    xy.label,
    xy.marker,
    xy.arrow,
    xy.callout,
)

CHROME_AND_BEHAVIOR = (
    xy.legend,
    xy.tooltip,
    xy.colorbar,
    xy.modebar,
    xy.theme,
    xy.interaction_config,
    xy.animation,
    xy.spring,
)


@dataclass(frozen=True, slots=True)
class ComponentApiParameter:
    """One generated callable parameter shared by HTML and Markdown output."""

    name: str
    type_name: str
    description: str
    default: str | None = None
    required: bool = False
    forwarded: bool = False
    href: str | None = None
    fixed: bool = False

    @property
    def display_description(self) -> str:
        """Scope the inherited constructor default when the factory pins its own value."""
        if not self.fixed:
            return self.description
        inherited = self.description.replace("(default)", "(Chart constructor default)")
        return f"Fixed by this factory. {inherited}"

    @property
    def is_event(self) -> bool:
        """Separate event callbacks from other callable inputs such as reducers."""
        return self.name.startswith("on_") and "Callable[" in self.type_name

    @property
    def default_label(self) -> str:
        """Keep the Python literal None distinct from a missing default."""
        if self.default is not None:
            return self.default
        return "Required" if self.required else "—"


@dataclass(frozen=True, slots=True)
class ComponentApiReference:
    """Inspected public callable shared by all documentation renderers."""

    display_name: str
    summary: str
    parameters: tuple[ComponentApiParameter, ...]
    component: Callable[..., Any]


@dataclass(frozen=True, slots=True)
class _ParameterTable:
    """One set of parameters displayed together on both surfaces."""

    title: str
    parameters: tuple[ComponentApiParameter, ...]

    @property
    def headers(self) -> tuple[str, ...]:
        """Use the same column labels for HTML and Markdown."""
        first = "Event" if self.title == "Events" else "Prop"
        return (first, "Type", "Default", "Description")


def _format_annotation(annotation: Any) -> str:
    """Format an inspected annotation like the shared Reflex docs API table."""
    if annotation is inspect.Parameter.empty:
        return "Any"
    if isinstance(annotation, str):
        return annotation.replace("typing.", "")
    return getattr(annotation, "__name__", str(annotation).replace("typing.", ""))


def _format_default(default: Any) -> str | None:
    """Format a stable, compact default value for generated documentation."""
    if callable(default):
        return getattr(default, "__name__", type(default).__name__)
    value = repr(default)
    if " object at 0x" in value:
        return None
    return value


def _parameter_descriptions(docstring: str) -> dict[str, str]:
    """Extract Google-style argument descriptions from a callable docstring."""
    descriptions: dict[str, str] = {}
    current: str | None = None
    in_args = False
    for line in docstring.splitlines():
        stripped = line.strip()
        if stripped in {"Args:", "Arguments:", "Parameters:"}:
            in_args = True
            current = None
            continue
        if not in_args:
            continue
        if stripped and not line.startswith((" ", "\t")):
            break
        if not stripped:
            continue
        if ":" in stripped and not stripped.startswith(":"):
            name, description = stripped.split(":", 1)
            name = name.split("(", 1)[0].strip().lstrip("*")
            if name.isidentifier():
                current = name
                descriptions[current] = description.strip()
                continue
        if current is not None:
            descriptions[current] = f"{descriptions[current]} {stripped}".strip()
    return descriptions


def _summary(docstring: str) -> str:
    """Return the opening paragraph of a callable docstring."""
    return docstring.strip().split("\n\n", 1)[0].replace("\n", " ")


def _parameter_description(
    parameter: inspect.Parameter,
    descriptions: Mapping[str, str],
) -> str:
    """Return explicit or generated prose for one callable parameter."""
    if description := descriptions.get(parameter.name):
        return description
    is_required = parameter.default is inspect.Parameter.empty
    default = None if is_required else _format_default(parameter.default)
    if parameter.kind is inspect.Parameter.VAR_POSITIONAL:
        return "Additional positional arguments."
    if parameter.kind is inspect.Parameter.VAR_KEYWORD:
        return "Additional keyword arguments."
    if is_required:
        return "Required."
    if default is None:
        return "Optional."
    return f"Defaults to {default}."


def _heading_id(name: str) -> str:
    """Convert a display name to the Reflex API table's fragment identifier."""
    return _NON_ID_CHARACTER.sub("-", name.lower()).strip("-")


def _inspect_reference(
    component: Callable[..., Any],
    display_name: str,
    *,
    expand: bool = True,
) -> ComponentApiReference:
    """Inspect one signature, optionally expanding its forwarded keyword options."""
    docstring = inspect.getdoc(component) or ""
    descriptions = _parameter_descriptions(docstring)
    own = dict(inspect.signature(component).parameters)
    if component is xy.Chart.__init__:
        del own["self"], own["kind"]

    source = _FORWARDED_AXIS_COMPONENTS.get(component)
    if component in _CHART_FACTORY_COMPONENTS:
        source = xy.Chart.__init__
    parameters = list(own.values())
    if source and expand:
        descriptions = {**_parameter_descriptions(inspect.getdoc(source) or ""), **descriptions}
        excluded = _REFUSED_POLAR_AXIS_PARAMETERS.get(component, {"self", "kind", "children"})
        parameters = [p for p in parameters if p.kind is not inspect.Parameter.VAR_KEYWORD]
        parameters.extend(
            param
            for name, param in inspect.signature(source).parameters.items()
            if name not in own
            and name not in excluded
            and param.kind is not inspect.Parameter.VAR_KEYWORD
        )

    # Animation's sentinel means inherit the enclosing policy. Read the
    # effective standalone defaults from the public factory itself.
    animation = xy.animation() if component is xy.animation else None
    entries = []
    for parameter in parameters:
        name = parameter.name
        prefix = {inspect.Parameter.VAR_KEYWORD: "**", inspect.Parameter.VAR_POSITIONAL: "*"}.get(
            parameter.kind, ""
        )
        value = parameter.default
        fixed_coords = name == "coords" and component in _POLAR_FACTORIES
        if animation is not None:
            value = getattr(animation, name)
        elif fixed_coords:
            value = "polar"
        elif component is xy.wind_rose and name == "zoom":
            value = True
        # FacetChart rejects the by=None sentinel before it builds any panels.
        no_default = value is inspect.Parameter.empty or (
            component is xy.facet_chart and name == "by"
        )
        entries.append(
            ComponentApiParameter(
                name=f"{prefix}{name}",
                type_name=_format_annotation(parameter.annotation),
                description=_parameter_description(parameter, descriptions),
                default=None if no_default else _format_default(value),
                required=no_default and not prefix,
                fixed=fixed_coords,
                forwarded=name not in own,
                href=f"#{_heading_id(_SHARED_CHART_PROPS)}"
                if prefix == "**" and component in _CHART_FACTORY_COMPONENTS
                else None,
            )
        )
    return ComponentApiReference(display_name, _summary(docstring), tuple(entries), component)


def component_api_paths(metadata: Mapping[str, Any]) -> tuple[str, ...]:
    """Read and validate the shape of a page's component API frontmatter.

    Args:
        metadata: Parsed Markdown frontmatter mapping.

    Returns:
        Declared component paths, or an empty tuple.

    Raises:
        TypeError: If ``components`` is not a list of strings.
        ValueError: If a path is duplicated or outside a supported namespace.
    """
    value = metadata.get(COMPONENT_API_METADATA_KEY)
    if value is None:
        return ()
    if not isinstance(value, list):
        msg = "Documentation frontmatter 'components' must be a list"
        raise TypeError(msg)

    paths: list[str] = []
    seen: set[str] = set()
    for component_path in value:
        if not isinstance(component_path, str):
            msg = "Documentation component paths must be strings"
            raise TypeError(msg)
        if component_path in seen:
            msg = f"Duplicate documentation component path: {component_path!r}"
            raise ValueError(msg)
        seen.add(component_path)
        namespace, separator, public_name = component_path.partition(".")
        if (
            namespace not in _COMPONENT_API_NAMESPACES
            or not separator
            or not public_name
            or "." in public_name
        ):
            msg = f"Invalid documentation component path: {component_path!r}"
            raise ValueError(msg)
        paths.append(component_path)
    return tuple(paths)


@cache
def _component_api_references(
    component_paths: tuple[str, ...],
) -> tuple[ComponentApiReference, ...]:
    """Resolve and inspect a validated tuple once for every docs compilation."""
    references: list[ComponentApiReference] = []
    for component_path in component_paths:
        namespace, _, public_name = component_path.partition(".")
        module = _COMPONENT_API_NAMESPACES[namespace]
        if public_name not in getattr(module, "__all__", ()):
            msg = f"Non-public documentation component: {component_path!r}"
            raise ValueError(msg)
        component = getattr(module, public_name, None)
        if not callable(component):
            msg = f"Unknown documentation component: {component_path!r}"
            raise ValueError(msg)

        references.append(_inspect_reference(component, component_path))
    return tuple(references)


def component_api_references(
    component_paths: Sequence[str],
) -> tuple[ComponentApiReference, ...]:
    """Resolve public callables into their shared documentation metadata.

    Args:
        component_paths: Validated public component paths.

    Returns:
        Cached callable metadata in declaration order.

    Raises:
        ValueError: If a component is not exported or callable.
    """
    return _component_api_references(tuple(component_paths))


def component_api_callables(
    component_paths: Sequence[str],
) -> tuple[Callable[..., Any], ...]:
    """Return resolved public callables from the cached metadata model."""
    return tuple(reference.component for reference in component_api_references(component_paths))


def _page_references(
    references: Sequence[ComponentApiReference],
) -> Sequence[ComponentApiReference]:
    """Show forwarded Chart options once when factories share them unchanged."""
    factories = [r for r in references if r.component in _CHART_FACTORY_COMPONENTS]
    if len(factories) < 2:
        return references
    groups = {tuple(p for p in r.parameters if p.forwarded) for r in factories}
    if len(groups) != 1:
        return references
    shared = groups.pop()
    if not shared:
        return references
    return (
        *(
            replace(r, parameters=tuple(p for p in r.parameters if not p.forwarded))
            if r in factories
            else r
            for r in references
        ),
        ComponentApiReference(_SHARED_CHART_PROPS, "", shared, xy.Chart),
    )


def _tables(reference: ComponentApiReference) -> tuple[_ParameterTable, ...]:
    """Keep callbacks and inherited fields apart from the callable's own props."""
    axis = reference.component in _FORWARDED_AXIS_COMPONENTS
    shared = "Shared axis props" if axis else _SHARED_CHART_PROPS
    groups: dict[str, list[ComponentApiParameter]] = {"Props": [], shared: [], "Events": []}
    for entry in reference.parameters:
        if reference.component is xy.Chart.__init__ and entry.name == "children":
            # A factory passes its positional children itself. This is a
            # constructor argument, never a keyword for the caller's **props.
            groups["Constructor input supplied by the factory"] = [entry]
        elif entry.is_event:
            groups["Events"].append(entry)
        elif entry.forwarded and reference.display_name != _SHARED_CHART_PROPS:
            groups[shared].append(entry)
        else:
            groups["Props"].append(entry)
    return tuple(_ParameterTable(name, tuple(rows)) for name, rows in groups.items() if rows)


def _type_cell(entry: ComponentApiParameter) -> rx.Component:
    """Use a native disclosure for long annotations, including on touch screens."""
    label = entry.type_name
    if len(label) <= 19:
        return rx.el.code(label, class_name="xy-api-type")
    family = label.partition("[")[0]
    return rx.el.details(
        rx.el.summary(
            rx.el.code(f"{family}[…]" if "[" in label else "Full type"),
            aria_label=f"Full type for {entry.name}",
        ),
        rx.el.code(label, class_name="xy-api-full-type"),
        class_name="xy-api-disclosure",
    )


def _inline(text: str) -> rx.Component | str:
    """Render inline code and links in the original docstring."""
    if "`" in text or "](" in text:
        return render_inline_markdown(text)
    return text


def _table_row(entry: ComponentApiParameter) -> rx.Component:
    """Keep every field in its own cell with a row heading."""
    name = rx.el.code(entry.name)
    return rx.el.tr(
        rx.el.th(rx.el.a(name, href=entry.href) if entry.href else name, scope="row"),
        rx.el.td(_type_cell(entry)),
        rx.el.td(
            rx.el.code(entry.default) if entry.default is not None else entry.default_label,
            class_name="xy-api-default",
        ),
        rx.el.td(_inline(entry.display_description), class_name="xy-api-description"),
    )


def _table(reference: ComponentApiReference, table: _ParameterTable) -> rx.Component:
    """Attach accessible row and column names to the four-column reference."""
    return rx.el.div(
        rx.el.h4(table.title, class_name="xy-api-label"),
        rx.el.div(
            rx.el.table(
                rx.el.thead(rx.el.tr(*(rx.el.th(title, scope="col") for title in table.headers))),
                rx.el.tbody(*(_table_row(entry) for entry in table.parameters)),
                aria_label=f"{reference.display_name} {table.title}",
            ),
            class_name="xy-api-frame",
        ),
    )


def _component_api_reference(reference: ComponentApiReference) -> rx.Component:
    """Render one callable with its stable public fragment identifier."""
    return rx.el.section(
        rx.el.h3(
            reference.display_name,
            id=_heading_id(reference.display_name),
            class_name="docs-heading xy-api-name",
        ),
        rx.el.div(_inline(reference.summary), class_name="xy-api-summary")
        if reference.summary
        else rx.fragment(),
        *(_table(reference, table) for table in _tables(reference)),
        class_name="xy-api",
    )


def component_page_api(
    references: Sequence[ComponentApiReference],
) -> rx.Component:
    """Render generated reference tables for one component guide."""
    return rx.el.div(
        *(_component_api_reference(reference) for reference in _page_references(references)),
        class_name="xy-api-list",
    )


def _markdown_cell(value: str) -> str:
    """Escape generated text for one GitHub-Flavored Markdown table cell."""
    return " ".join(value.split()).replace("|", r"\|")


def _markdown_row(entry: ComponentApiParameter) -> str:
    """Include full annotations and preserve Python defaults in Markdown."""
    name = f"`{entry.name}`"
    if entry.href:
        # Unlike the standalone HTML page, the combined Markdown has many
        # headings named Shared chart props. Always link to the owning page.
        name = f"[{name}]({PUBLIC_DOCS_URL}/api-reference/chart-factories/{entry.href})"
    default = f"`{entry.default}`" if entry.default is not None else entry.default_label
    cells = (name, f"`{entry.type_name}`", default, entry.display_description)
    return "| " + " | ".join(map(_markdown_cell, cells)) + " |"


def _reference_markdown(references: Sequence[ComponentApiReference], level: int = 3) -> str:
    """Serialize the exact same table groups used by the HTML reference."""
    lines = []
    heading = "#" * level
    for reference in _page_references(references):
        lines.extend((f"{heading} {reference.display_name}", ""))
        if reference.summary:
            lines.extend((reference.summary, ""))
        for table in _tables(reference):
            lines.extend(
                (
                    f"{heading}# {table.title}",
                    "",
                    "| " + " | ".join(table.headers) + " |",
                    "| --- | --- | --- | --- |",
                )
            )
            lines.extend(_markdown_row(entry) for entry in table.parameters)
            lines.append("")
    return "\n".join(lines)


def component_api_markdown(
    references: Sequence[ComponentApiReference],
) -> str:
    """Serialize the same API metadata used by the Reflex component tables."""
    if not references:
        return ""
    return f"## {API_REFERENCE_HEADING}\n\n{_reference_markdown(references)}"


_FAQ_HEADING = re.compile(r"^## FAQ\s*$", re.MULTILINE)


def split_faq_section(content: str) -> tuple[str, str | None]:
    """Split authored Markdown at its FAQ heading.

    The generated API Reference is inserted between the body and the FAQ, so
    the FAQ stays the final section on every surface (HTML page, per-page
    Markdown, and llms-full.txt).
    """
    match = _FAQ_HEADING.search(content)
    if match is None:
        return content, None
    return content[: match.start()], content[match.start() :]


def append_component_api_markdown(
    content: str,
    metadata: Mapping[str, Any],
) -> str:
    """Insert a generated Markdown API section when frontmatter declares one.

    The section lands after the authored body but before any FAQ, matching the
    rendered page order.
    """
    paths = component_api_paths(metadata)
    if not paths:
        return content
    section = component_api_markdown(component_api_references(paths))
    body, faq = split_faq_section(content)
    if faq is None:
        return f"{content.rstrip()}\n\n{section}"
    return f"{body.rstrip()}\n\n{section.rstrip()}\n\n{faq.strip()}\n"


@cache
def _inventory(name: str) -> tuple[tuple[str, tuple[ComponentApiReference, ...]], ...]:
    """Resolve only the five callable inventories embedded in the API guides."""
    if name == "chart_containers_api":
        return (("", (_inspect_reference(xy.Chart.__init__, _SHARED_CHART_PROPS),)),)
    if name == "chart_factories_api":
        groups = CHART_FACTORY_GROUPS
    else:
        components = {
            "marks_api": MARKS,
            "axes_and_annotations_api": AXES_AND_ANNOTATIONS,
            "chrome_and_behavior_api": CHROME_AND_BEHAVIOR,
        }[name]
        groups = (("", components),)
    # The chart inventory links **props to the constructor table later
    # on the same page instead of repeating every option for each factory.
    return tuple(
        (
            title,
            tuple(_inspect_reference(fn, f"xy.{fn.__name__}", expand=False) for fn in functions),
        )
        for title, functions in groups
    )


def generated_api_markdown(name: str) -> str:
    """Expand an API inventory fence using its HTML renderer's source data."""
    return "\n".join(
        (f"### {title}\n\n" if title else "") + _reference_markdown(entries, 4 if title else 3)
        for title, entries in _inventory(name)
    )


def _inventory_html(name: str) -> rx.Component:
    """Render the same grouped inventory as the agent-readable export."""
    return rx.el.div(
        *(
            rx.el.section(
                rx.el.h3(title, class_name="docs-heading") if title else rx.fragment(),
                component_page_api(entries),
            )
            for title, entries in _inventory(name)
        )
    )


def chart_factories_api() -> rx.Component:
    """Render chart factories grouped like the Chart Gallery."""
    return _inventory_html("chart_factories_api")


def chart_containers_api() -> rx.Component:
    """Render chart-container API tables."""
    return _inventory_html("chart_containers_api")


def marks_api() -> rx.Component:
    """Render mark API tables."""
    return _inventory_html("marks_api")


def axes_and_annotations_api() -> rx.Component:
    """Render axis and annotation API tables."""
    return _inventory_html("axes_and_annotations_api")


def chrome_and_behavior_api() -> rx.Component:
    """Render chart chrome and behavior API tables."""
    return _inventory_html("chrome_and_behavior_api")


__all__ = [
    "API_REFERENCE_HEADING",
    "AXES_AND_ANNOTATIONS",
    "CHART_FACTORY_GROUPS",
    "CHROME_AND_BEHAVIOR",
    "COMPONENT_API_METADATA_KEY",
    "MARKS",
    "ComponentApiParameter",
    "ComponentApiReference",
    "append_component_api_markdown",
    "axes_and_annotations_api",
    "chart_containers_api",
    "chart_factories_api",
    "chrome_and_behavior_api",
    "component_api_callables",
    "component_api_markdown",
    "component_api_paths",
    "component_api_references",
    "component_page_api",
    "generated_api_markdown",
    "marks_api",
]
