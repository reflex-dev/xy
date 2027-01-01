"""Tests for the agent-readable documentation files and page actions."""

from pathlib import Path

import pytest
from reflex_site_shared.docs.content import discover_docs
from rxconfig import config
from xy_docs.api_reference import API_REFERENCE_HEADING, component_api_paths
from xy_docs.breadcrumb import xy_docs_breadcrumb
from xy_docs.config import DOCS_CONFIG
from xy_docs.constants import LLMS_FULL_TXT_PATH, PUBLIC_DOCS_URL
from xy_docs.plugins import (
    XYDocsAgentFilesPlugin,
    _markdown_directive,
    build_llms_full_txt,
    build_llms_txt,
    markdown_asset_path,
    page_markdown_with_api_reference,
)
from xy_docs.prerender import XyDocsMarkdownPlugin
from xy_docs.sidebar import xy_docs_sidebar
from xy_docs.xy_docs import _llms_txt_directive


def _headings(content: str, level: int) -> list[str]:
    """Collect headings of one level, ignoring fenced code blocks."""
    prefix = "#" * level + " "
    headings: list[str] = []
    in_fence = False
    for line in content.splitlines():
        if line.lstrip().startswith(("```", "~~~")):
            in_fence = not in_fence
        elif not in_fence and line.startswith(prefix):
            headings.append(line)
    return headings


def test_markdown_asset_paths_match_published_assets() -> None:
    """Every derived Markdown path is actually published for its page."""
    published = {
        path.as_posix()
        for path, _content in XyDocsMarkdownPlugin(docs=DOCS_CONFIG).get_static_assets()
    }
    for page in discover_docs(DOCS_CONFIG):
        asset = markdown_asset_path(page)
        assert any(path.endswith(asset) for path in published), page.route


def test_llms_txt_indexes_every_page_under_the_public_url() -> None:
    """The index links llms-full.txt and each page's public Markdown URL."""
    content = build_llms_txt(DOCS_CONFIG)
    assert f"({PUBLIC_DOCS_URL}{LLMS_FULL_TXT_PATH})" in content
    assert len(content) < 50_000
    assert content.startswith(
        "# XY Documentation\n\n> XY is a high-performance plotting library for Python and Reflex."
    )
    assert "\n## Docs\n\n" in content
    expected_sections = (
        "Overview",
        "Core Concepts",
        "Styling",
        "Chart Gallery",
        "Components",
        "Integrations",
        "Guides",
        "Advanced",
        "API Reference",
    )
    positions = [content.index(f"### {section}\n") for section in expected_sections]
    assert positions == sorted(positions)
    chart_gallery = content.split("### Chart Gallery\n", maxsplit=1)[1].split(
        "### Components\n", maxsplit=1
    )[0]
    assert f"({PUBLIC_DOCS_URL}/overview/gallery.md)" in chart_gallery
    for page in discover_docs(DOCS_CONFIG):
        title = page.content.lstrip().splitlines()[0].removeprefix("# ")
        assert page.description
        line = f"- [{title}]({PUBLIC_DOCS_URL}/{markdown_asset_path(page)}): {page.description}"
        assert line in content.splitlines(), page.route
        assert content.count(f"({PUBLIC_DOCS_URL}/{markdown_asset_path(page)})") == 1


def test_llms_full_txt_keeps_section_headers_above_page_content() -> None:
    """The combined file has one H1 and an H2 section per page."""
    content = build_llms_full_txt(DOCS_CONFIG)
    assert _headings(content, level=1) == ["# XY Documentation"]
    section_headers = _headings(content, level=2)
    assert len(section_headers) == len(discover_docs(DOCS_CONFIG))
    for page in discover_docs(DOCS_CONFIG):
        title = page.content.lstrip().splitlines()[0].removeprefix("# ")
        assert f"## {title}" in section_headers


def test_component_api_is_present_in_every_agent_markdown_export() -> None:
    """Publish Reflex-style API tables to page Markdown and llms-full.txt."""
    pages = {page.route: page for page in discover_docs(DOCS_CONFIG)}
    page = pages["/components/axes/"]
    component_paths = component_api_paths(page.metadata)
    assert component_paths == ("xy.x_axis", "xy.y_axis")

    page_markdown = page_markdown_with_api_reference(page)
    published_assets = dict(XyDocsMarkdownPlugin(docs=DOCS_CONFIG).get_static_assets())
    published_markdown = next(
        content
        for path, content in published_assets.items()
        if path.as_posix().endswith(markdown_asset_path(page))
    )
    llms_full = build_llms_full_txt(DOCS_CONFIG)

    for content, prefix in ((page_markdown, ""), (published_markdown, ""), (llms_full, "#")):
        assert f"\n{prefix}## {API_REFERENCE_HEADING}\n" in content
        assert f"\n{prefix}### xy.x_axis\n" in content
        assert f"\n{prefix}### xy.y_axis\n" in content
        assert "| Prop | Type | Default | Description |" in content

    assert published_markdown == page_markdown
    assert published_markdown.startswith(f"{_markdown_directive()}\n\n# ")


def test_every_page_markdown_has_the_agent_discovery_directive() -> None:
    """Every direct and trailing-slash Markdown asset advertises llms.txt."""
    directive = _markdown_directive()
    assets = XyDocsMarkdownPlugin(docs=DOCS_CONFIG).get_static_assets()
    assert assets
    assert all(content.startswith(f"{directive}\n\n") for _path, content in assets)


def test_html_shell_has_the_agent_discovery_directive() -> None:
    """The hidden HTML directive uses the canonical XY llms.txt URL."""
    rendered = str(_llms_txt_directive())
    assert "For AI agents: the complete XY documentation index is at" in rendered
    assert f"{PUBLIC_DOCS_URL}/llms.txt" in rendered
    assert "Markdown versions are available" in rendered
    assert "sr-only" in rendered


def test_agent_files_publish_under_the_frontend_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Both agent files land inside the configured frontend path."""
    monkeypatch.setattr("xy_docs.plugins.get_config", lambda: config)
    assets = XYDocsAgentFilesPlugin(docs=DOCS_CONFIG).get_static_assets()
    paths = {path for path, _content in assets}
    root = Path("public") / config.frontend_path.strip("/")
    assert paths == {root / "llms.txt", root / "llms-full.txt"}


def test_breadcrumb_actions_use_public_and_local_urls() -> None:
    """Page actions point at this site's Markdown, not root-relative paths."""
    for page in discover_docs(DOCS_CONFIG):
        if page.route.strip("/"):
            break
    rendered = str(xy_docs_breadcrumb(page, xy_docs_sidebar(page.route)))
    asset = markdown_asset_path(page)
    public_host_and_path = PUBLIC_DOCS_URL.removeprefix("https://")
    assert f"{public_host_and_path}/{asset}" in rendered
    assert f"{PUBLIC_DOCS_URL}{LLMS_FULL_TXT_PATH}" in rendered
    assert f"{config.frontend_path}/{asset}" in rendered
