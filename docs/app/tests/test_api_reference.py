"""Generated XY references share exact signatures and grouping across outputs."""

from inspect import signature

from xy_docs.api_reference import (
    chart_containers_api,
    chart_factories_api,
    component_api_markdown,
    component_api_references,
    component_page_api,
    generated_api_markdown,
)

import xy


def test_defaults_distinguish_none_required_and_variadic_parameters() -> None:
    """Required arguments, missing defaults and the literal None are distinct."""
    references = component_api_references(("xy.pie_chart",))
    markdown = component_api_markdown(references)
    assert "| Prop | Type | Default | Description |" in markdown
    assert "| `labels` | `Sequence[Any]` | Required |" in markdown
    assert "| `*children` | `Component` | — |" in markdown
    assert "| `colors` | `Optional[Sequence[str]]` | `None` |" in markdown
    assert "| `coords` | `str` | `'polar'` |" in markdown
    assert "#### Shared chart props" in markdown
    assert "#### Events" in markdown
    assert markdown.count("| `on_hover` |") == 1
    assert "| `on_hover` |" in markdown.split("#### Events")[1]


def test_collapsed_types_keep_complete_annotations_and_event_signatures() -> None:
    """A keyboard-accessible disclosure exposes each full type on the page."""
    references = component_api_references(("xy.animation", "xy.hexbin"))
    html = str(component_page_api(references))
    markdown = component_api_markdown(references)
    assert 'id:"xy-animation"' in html
    assert 'scope:"col"' in html and 'scope:"row"' in html
    assert '"details"' in html and '"summary"' in html
    assert "Full type for on_start" in html
    assert "Optional[Callable[[dict], None]]" in html
    assert "| Event | Type | Default | Description |" in markdown
    assert "| `on_start` | `Optional[Callable[[dict], None]]` | `None` |" in markdown
    assert "| `duration` | `float` | `400.0` |" in markdown
    assert "object at 0x" not in markdown
    assert "object at 0x" not in html
    _, hexbin = markdown.split("### xy.hexbin")
    assert "reduce_C_function" in hexbin and "#### Events" not in hexbin


def test_multiple_factories_share_forwarded_parameters_only_once() -> None:
    """Keep component-specific fields and deduplicate identical Chart parameters."""
    references = component_api_references(("xy.chart", "xy.facet_chart"))
    html = str(component_page_api(references))
    markdown = component_api_markdown(references)
    assert markdown.count("| `width` |") == 1
    assert markdown.count("| `on_click` |") == 1
    assert markdown.index("### xy.facet_chart") < markdown.index("| `gap` |")
    assert "### Shared chart props" in markdown
    assert 'id:"shared-chart-props"' in html
    assert 'id:"xy-facet-chart"' in html
    assert "| `width` | `int \\| str` | `900` |" in markdown


def test_generated_inventory_matches_html_and_links_to_shared_chart_options() -> None:
    """Both API inventory fences preserve the callable and container anchors."""
    markdown = generated_api_markdown("chart_factories_api")
    html = str(chart_factories_api())
    assert "### Line and Area" in markdown
    assert "xy.line_chart" in markdown
    assert "#shared-chart-props" in markdown and "#shared-chart-props" in html
    assert markdown.count("| `width` |") == 0
    assert 'id:"xy-line-chart"' in html
    shared = generated_api_markdown("chart_containers_api")
    assert "### Shared chart props" in shared
    assert 'id:"shared-chart-props"' in str(chart_containers_api())
    for name in signature(xy.Chart).parameters:
        assert shared.count(f"| `{name}` |") == int(name != "kind")
    assert "| `self` |" not in shared


def test_factory_defaults_are_scoped_to_the_callable() -> None:
    """Separate fixed polar coordinates and required facets from constructor defaults."""
    for name in ("polar_chart", "pie_chart", "polar_bar_chart", "radar_chart", "wind_rose"):
        refs = component_api_references((f"xy.{name}",))
        markdown = component_api_markdown(refs)
        row = next(line for line in markdown.splitlines() if line.startswith("| `coords` |"))
        assert "`'polar'`" in row
        assert "Fixed by this factory" in row
        assert "(Chart constructor default)" in row and "(default)" not in row
        assert "Fixed by this factory" in str(component_page_api(refs))
    facet = component_api_references(("xy.facet_chart",))
    markdown = component_api_markdown(facet)
    assert "| `by` | `Union[str, ArrayLike, None]` | Required |" in markdown
    assert "| `coords` | `str` | `'cartesian'` |" in markdown


def test_factory_keywords_exclude_constructor_inputs_and_link_to_the_public_inventory() -> None:
    """Combined Markdown has repeated shared-prop headings, so local fragments are ambiguous."""
    inventory = generated_api_markdown("chart_factories_api")
    assert "](#shared-chart-props)" not in inventory
    assert (
        "](https://reflex.dev/docs/xy/api-reference/chart-factories/#shared-chart-props)"
        in inventory
    )
    shared = generated_api_markdown("chart_containers_api")
    props, constructor = shared.split("#### Constructor input supplied by the factory")
    assert "| `children` |" not in props
    assert "| `children` |" in constructor
    assert "Constructor input supplied by the factory" in str(chart_containers_api())
