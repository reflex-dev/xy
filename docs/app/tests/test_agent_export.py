"""Cross-check generated Markdown against authored examples and public routes."""

import ast
import runpy
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest
from reflex_docgen.markdown import Block, CodeBlock, DirectiveBlock, parse_document
from reflex_site_shared.docs import discover_docs
from xy_docs import api_reference
from xy_docs.config import DOCS_CONFIG
from xy_docs.constants import PUBLIC_DOCS_URL
from xy_docs.gallery import _GALLERY_GROUPS
from xy_docs.plugins import (
    _markdown_directive,
    build_llms_full_txt,
    markdown_asset_path,
    page_markdown_with_api_reference,
)
from xy_docs.prerender import XyDocsMarkdownPlugin


def _examples(blocks: tuple[Block, ...]) -> Iterator[tuple[str, str]]:
    """Collect visible examples, including the installation commands inside tabs."""
    for block in blocks:
        if isinstance(block, DirectiveBlock):
            yield from _examples(block.children)
        elif isinstance(block, CodeBlock):
            if not block.flags:
                yield block.language, block.content
            elif "demo" in block.flags:
                yield block.language, block.content.replace("# --- chart ---\n", "")


@pytest.mark.parametrize("mount", ["", "/docs/xy"])
def test_every_published_article_preserves_visible_examples_and_matches_combined(
    monkeypatch: pytest.MonkeyPatch, mount: str
) -> None:
    """Verify both Markdown aliases and the full file, including every generated API."""
    # A root checkout and the standalone docs app resolve different Reflex configs.
    monkeypatch.setattr(
        "xy_docs.prerender.get_config", lambda: SimpleNamespace(frontend_path=mount)
    )
    root = Path("public") / mount.lstrip("/")
    assets = dict(XyDocsMarkdownPlugin(docs=DOCS_CONFIG).get_static_assets())
    full = build_llms_full_txt(DOCS_CONFIG)
    pages = discover_docs(DOCS_CONFIG)
    assert len(assets) == 2 * len(pages)
    assert _markdown_directive() not in full
    assert full.count(f"\nSource: {PUBLIC_DOCS_URL}/") == len(pages) + 1
    for page in pages:
        asset = markdown_asset_path(page)
        direct = assets[root / asset]
        assert direct == assets[root / page.route.strip("/") / ".md"]
        title = page.content.lstrip().splitlines()[0].removeprefix("# ")
        header = f"{_markdown_directive()}\n\n# {title}\n"
        assert direct.startswith(header), page.route
        article = direct.removeprefix(header).strip()
        source = f"Source: {PUBLIC_DOCS_URL}/{asset}"
        assert full.count(source + "\n") == 1
        section = full.split(f"## {title}\n\n{source}\n\n", 1)[1]
        in_fence = False
        for standalone, combined in zip(article.splitlines(), section.splitlines(), strict=False):
            if standalone.lstrip().startswith(("~~~", "```")):
                in_fence = not in_fence
            prefix = "#" if not in_fence and standalone.startswith("##") else ""
            assert prefix + standalone == combined, (page.route, standalone)
        assert len(section.splitlines()) >= len(article.splitlines())

        published = parse_document(article).blocks
        assert not any(isinstance(b, DirectiveBlock) for b in published), page.route
        assert all(not b.flags for b in published if isinstance(b, CodeBlock)), page.route
        examples = list(_examples(published))
        assert examples == list(_examples(parse_document(page.content).blocks)), page.route
        for language, code in examples:
            if language == "python":
                ast.parse(code, filename=str(page.relative_path))


def test_generated_inventories_and_gallery_use_the_rendered_data() -> None:
    """Agent readers receive the API tables and gallery destinations instead of helper calls."""
    pages = {page.route: page for page in discover_docs(DOCS_CONFIG)}
    inventories = {
        "/api-reference/chart-factories/": ("chart_factories_api", "chart_containers_api"),
        "/api-reference/marks-and-components/": (
            "marks_api",
            "axes_and_annotations_api",
            "chrome_and_behavior_api",
        ),
    }
    for route, names in inventories.items():
        content = page_markdown_with_api_reference(pages[route])
        for name in names:
            table = api_reference.generated_api_markdown(name).strip()
            assert table and content.count(table) == 1, name
            assert f"{name}()" not in content
    gallery = page_markdown_with_api_reference(pages["/overview/gallery/"])
    for group in _GALLERY_GROUPS:
        for item in group.items:
            route = item.route or group.route
            fragment = f"#{item.fragment}" if item.fragment else ""
            assert route in pages
            assert f"[{item.title}]({PUBLIC_DOCS_URL}{route}{fragment})" in gallery


def test_prerendered_fragment_links_resolve_on_their_own_target_page() -> None:
    """Check real fragment IDs, including escaped punctuation and same-page links."""
    validator = runpy.run_path(str(Path(__file__).parents[1] / "scripts/check_html_routes.py"))
    parse = validator["_parse_html"]
    check = validator["validate_route_anchors"]
    pages = {
        "/": parse(
            '<a href="#intro" id="intro">Intro</a><a href="/docs/xy/charts/#a%2Cb">Chart</a>'
        ),
        "/charts/": parse(
            '<h2 id="a,b">Chart</h2><a href="https://other.test/#external">Other</a>'
        ),
    }
    check(pages)
    pages["/charts/"] = parse('<h2 id="intro">Intro</h2>')
    with pytest.raises(RuntimeError, match="a%2Cb"):
        check(pages)
