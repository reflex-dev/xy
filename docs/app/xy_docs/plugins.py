"""XY-specific compiler assets for agent-readable documentation."""

from __future__ import annotations

import dataclasses
import re
from collections import defaultdict
from pathlib import Path
from textwrap import dedent
from typing import Any

from reflex.constants import Dirs
from reflex_base.config import get_config
from reflex_base.plugins import Plugin
from reflex_site_shared.docs import DocsPage, DocsSiteConfig, discover_docs

from xy_docs import api_reference
from xy_docs.constants import LLMS_FULL_TXT_PATH, LLMS_TXT_PATH, PUBLIC_DOCS_URL
from xy_docs.gallery import _GALLERY_GROUPS

MARKDOWN_DIRECTIVE = (
    "> For AI agents: the complete XY documentation index is at "
    "[llms.txt]({llms_txt_url}). Markdown versions are available by appending "
    "`.md` or sending `Accept: text/markdown`."
)

_SECTION_TITLES = {
    "overview": "Overview",
    "core-concepts": "Core Concepts",
    "styling": "Styling",
    "charts": "Chart Gallery",
    "components": "Components",
    "integrations": "Integrations",
    "guides": "Guides",
    "advanced": "Advanced",
    "api-reference": "API Reference",
}
_SECTION_ORDER = tuple(_SECTION_TITLES.values())


def _public_url(path: str) -> str:
    """Return an absolute URL for an XY docs asset path."""
    return f"{PUBLIC_DOCS_URL}{path}"


def markdown_asset_path(page: DocsPage) -> str:
    """Return the route-relative Markdown asset path for a discovered page."""
    route = page.route.strip("/")
    if page.relative_path.stem.lower() == "index":
        return f"{route}/index.md" if route else "index.md"
    return f"{route}.md"


def _page_markdown_url(page: DocsPage) -> str:
    """Return the direct public Markdown asset URL for a discovered page."""
    return f"{PUBLIC_DOCS_URL}/{markdown_asset_path(page)}"


def _markdown_directive() -> str:
    """Return the standard agent discovery directive for published Markdown."""
    return MARKDOWN_DIRECTIVE.format(
        llms_txt_url=_public_url(LLMS_TXT_PATH),
    )


def _section_for_page(page: DocsPage) -> str:
    """Return the public navigation section for a discovered page."""
    if page.route == "/overview/gallery/":
        return "Chart Gallery"
    route_parts = tuple(part for part in page.route.split("/") if part)
    if not route_parts:
        return "Overview"
    segment = route_parts[0]
    return _SECTION_TITLES.get(segment, segment.replace("-", " ").title())


# Match entire fenced blocks. Nested tab samples have shorter delimiters,
# and literal directives inside ordinary code must pass through untouched.
_FENCE = re.compile(
    r"^(?P<indent> {0,3})(?P<ticks>~{3,}|`{3,})(?P<info>[^\n]*)\n"
    r"(?P<body>.*?)^(?P=indent)(?P=ticks)[ \t]*$(?P<gap>\n*)",
    re.MULTILINE | re.DOTALL,
)


def _page_title(page: DocsPage) -> str:
    """Use the visible page title, retaining inline code and punctuation."""
    heading = page.content.lstrip().partition("\n")[0]
    return heading[2:].strip() if heading.startswith("# ") else page.title


def _gallery_markdown() -> str:
    """Link to the same guides and fragments as the visual gallery."""
    lines = []
    for group in _GALLERY_GROUPS:
        lines.append(f"## {group.title}\n")
        for item in group.items:
            route = item.route or group.route
            if not route:
                raise ValueError(f"Gallery item {item.title!r} has no guide")
            fragment = f"#{item.fragment}" if item.fragment else ""
            lines.append(f"- [{item.title}]({_public_url(route)}{fragment})")
        lines.append("")
    return "\n".join(lines).rstrip()


def _readable_block(match: re.Match[str]) -> str:
    """Translate presentation fences without running embedded Python."""
    indent, ticks, info, body, gap = match.groups()
    if info == "md tabs":
        return _FENCE.sub(_readable_block, dedent(body)).rstrip() + gap
    if info == "md alert warning":
        return f"**Warning**\n\n{body.rstrip()}{gap}"
    if info in {"python demo-only exec", "python exec"}:
        # Only hidden previews and imports for the render helpers below.
        return ""
    if info == "python eval":
        name = body.strip().removesuffix("()")
        if name == "chart_examples_layout_marker":
            return ""
        if name == "chart_gallery_grid":
            return _gallery_markdown() + gap
        if name == "chart_playground":
            return (
                f"[Palette playground]({PUBLIC_DOCS_URL}/styling/examples/#palette-playground){gap}"
            )
        return api_reference.generated_api_markdown(name).rstrip() + gap
    if info.startswith("python demo exec"):
        code = re.sub(r"^# --- chart ---\n", "", body, flags=re.MULTILINE)
        return f"{indent}{ticks}python\n{code}{indent}{ticks}{gap}"
    return match[0]


def _article_markdown(page: DocsPage) -> str:
    """Use one public body for both standalone and combined exports."""
    content = _FENCE.sub(_readable_block, page.content)
    return api_reference.append_component_api_markdown(content, page.metadata).strip() + "\n"


def page_markdown_with_api_reference(page: DocsPage) -> str:
    """Return the discovery directive and the article without site metadata."""
    return f"{_markdown_directive()}\n\n{_article_markdown(page)}"


def build_llms_txt(config: DocsSiteConfig) -> str:
    """Build the comprehensive agent-readable index of public XY pages."""
    lines = [
        "# XY Documentation",
        "",
        (
            "> XY is a high-performance plotting library for Python and Reflex. "
            "Use this index to find agent-readable Markdown docs, or see "
            f"[llms-full.txt]({_public_url(LLMS_FULL_TXT_PATH)}) for the "
            "complete docs in one file."
        ),
        "",
        "## Docs",
        "",
    ]

    sections: dict[str, list[DocsPage]] = defaultdict(list)
    for page in discover_docs(config):
        sections[_section_for_page(page)].append(page)

    ordered_sections = [
        *[section for section in _SECTION_ORDER if section in sections],
        *sorted(section for section in sections if section not in _SECTION_ORDER),
    ]
    for section in ordered_sections:
        lines.extend((f"### {section}", ""))
        for page in sections[section]:
            description = f": {page.description}" if page.description else ""
            lines.append(f"- [{_page_title(page)}]({_page_markdown_url(page)}){description}")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def _nest_headings(article: str) -> str:
    """Place page sections under their H2 in the combined file, preserving code."""
    sections = []
    start = 0
    for fence in _FENCE.finditer(article):
        sections.append(re.sub(r"^#{2,5} ", r"#\g<0>", article[start : fence.start()], flags=re.M))
        sections.append(fence[0])
        start = fence.end()
    sections.append(re.sub(r"^#{2,5} ", r"#\g<0>", article[start:], flags=re.M))
    return "".join(sections)


def build_llms_full_txt(config: DocsSiteConfig) -> str:
    """Combine all public XY pages into one agent-readable Markdown file."""
    lines = [
        "# XY Documentation",
        f"Source: {PUBLIC_DOCS_URL}/",
        "",
        (
            "This file stitches together the full XY documentation as Markdown "
            "for AI agents and LLM indexing."
        ),
        "",
        (
            "For a navigable index with links to individual docs pages, see "
            f"[llms.txt]({_public_url(LLMS_TXT_PATH)})."
        ),
        "",
    ]
    for page in discover_docs(config):
        title = _page_title(page)
        article = _article_markdown(page).removeprefix(f"# {title}\n").lstrip("\n")
        lines.extend(
            (
                f"## {title}",
                "",
                f"Source: {_page_markdown_url(page)}",
                "",
                _nest_headings(article),
                "",
            )
        )
    return "\n".join(lines).rstrip() + "\n"


@dataclasses.dataclass(frozen=True, slots=True)
class XYDocsAgentFilesPlugin(Plugin):
    """Publish concise and complete agent-readable XY documentation."""

    docs: DocsSiteConfig

    def get_static_assets(self, **context: Any) -> tuple[tuple[Path, str], ...]:
        """Emit ``llms.txt`` and ``llms-full.txt`` under the frontend path."""
        root = Path(Dirs.PUBLIC)
        if frontend_path := get_config().frontend_path:
            root /= frontend_path.lstrip("/")
        return (
            (root / "llms.txt", build_llms_txt(self.docs)),
            (root / "llms-full.txt", build_llms_full_txt(self.docs)),
        )


__all__ = [
    "XYDocsAgentFilesPlugin",
    "build_llms_full_txt",
    "build_llms_txt",
    "markdown_asset_path",
    "page_markdown_with_api_reference",
]
