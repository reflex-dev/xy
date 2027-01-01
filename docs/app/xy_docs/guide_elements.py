"""Presentation for selected XY guide blocks, using the shared Markdown renderer."""

from __future__ import annotations

from collections.abc import Sequence

import reflex as rx
import reflex_components_internal as ui
from reflex_docgen.markdown import (
    Block,
    BoldSpan,
    CodeBlock,
    CodeSpan,
    DirectiveBlock,
    HeadingBlock,
    LineBreakSpan,
    LinkSpan,
    ListBlock,
    QuoteBlock,
    TextBlock,
    TextSpan,
)
from reflex_site_shared.docs.markdown import (
    ReflexDocTransformer,
    _render_spans,
    _spans_to_plaintext,
)

from xy_docs.code import copy_button

# Ordered lists of alternatives, reference material and precedence rules keep
# their ordinary markers. Only these sections ask readers to follow a sequence.
_PROCEDURES = {
    "Build Your Own Pie Block",
    "Build Your Own Radial Block",
    "Migration Path",
    "Report version and docs mismatches",
}
_DISCOVERY = {
    "Start here",
    "Choose your next step",
    "Where to go next",
    "Related Charts",
    "Related Polar Charts",
    "Guides",
    "Integrations",
}


def _discovery_cards(block: ListBlock) -> rx.Component | None:
    """Keep each sentence intact, including items with two independent links."""
    cards = []
    for item in block.items:
        if len(item.children) != 1 or not isinstance(item.children[0], TextBlock):
            return None
        spans = item.children[0].children
        links = [span for span in spans if isinstance(span, LinkSpan)]
        if not links:
            return None
        cards.append(
            rx.el.li(
                rx.el.div(*_render_spans(spans)),
                *([rx.icon("arrow-right", size=16, aria_hidden=True)] if len(links) == 1 else []),
                class_name="xy-guide-card" if len(links) == 1 else "xy-guide-card-multi",
            )
        )
    return rx.el.ul(*cards, class_name="xy-guide-cards", role="list")


def _callout(transformer: ReflexDocTransformer, block: DirectiveBlock | QuoteBlock) -> rx.Component:
    """Keep the warning and all its links visible even without JavaScript."""
    warning = isinstance(block, DirectiveBlock)
    children = list(block.children)
    body: list[rx.Component] = []
    if children and isinstance(children[0], HeadingBlock):
        body.append(rx.el.strong(*_render_spans(children[0].children)))
        children.pop(0)
    elif warning and children and isinstance(children[0], TextBlock):
        spans = children[0].children
        if spans and isinstance(spans[0], BoldSpan):
            body.append(
                rx.el.p(
                    ui.badge(
                        *_render_spans(spans[0].children), color="gray", size="sm", variant="soft"
                    ),
                    *_render_spans(spans[1:]),
                )
            )
            children.pop(0)
    body.extend(transformer.transform_block(child) for child in children)
    return rx.el.aside(
        rx.icon("triangle-alert" if warning else "info", size=17, aria_hidden=True),
        rx.el.div(*body),
        role="note",
        aria_label="Warning" if warning else "Note",
        class_name="xy-guide-callout",
    )


def _report_prompt(
    transformer: ReflexDocTransformer, title: TextBlock, block: ListBlock
) -> rx.Component | None:
    """Reuse the report checklist as a copyable Markdown issue template."""
    lines = []
    for item in block.items:
        if len(item.children) != 1 or not isinstance(item.children[0], TextBlock):
            return None
        parts = []
        for span in item.children[0].children:
            if isinstance(span, TextSpan):
                parts.append(span.text)
            elif isinstance(span, LineBreakSpan):
                parts.append(" ")
            elif isinstance(span, CodeSpan):
                parts.append(f"`{span.code}`")
            else:
                return None
        lines.append("- " + "".join(parts))
    label = _spans_to_plaintext(title.children)
    return rx.el.section(
        rx.el.div(
            rx.el.strong(label),
            rx.el.a(
                rx.icon("external-link", size=16, aria_hidden=True),
                aria_label="Open an XY issue",
                title="Open an XY issue",
                href="https://github.com/reflex-dev/xy/issues/new",
            ),
            copy_button(label + "\n\n" + "\n".join(lines), label="Copy report checklist"),
            class_name="xy-guide-prompt-tools",
        ),
        transformer.list_block(block),
        class_name="xy-guide-prompt",
    )


def _example_steps(
    transformer: ReflexDocTransformer, blocks: Sequence[Block], start: int
) -> tuple[rx.Component, int] | None:
    """Group consecutive instruction and example pairs without evaluating a fence twice."""
    end = start
    while (
        end + 1 < len(blocks)
        and isinstance(blocks[end], TextBlock)
        and isinstance(blocks[end + 1], CodeBlock)
    ):
        end += 2
    if end - start < 4:
        return None
    steps = rx.el.ol(
        *(
            rx.el.li(
                transformer.transform_block(blocks[i]),
                transformer.transform_block(blocks[i + 1]),
            )
            for i in range(start, end, 2)
        ),
        class_name="xy-guide-steps xy-example-steps",
        role="list",
    )
    return steps, end


def render_guide_blocks(
    transformer: ReflexDocTransformer, blocks: Sequence[Block]
) -> list[rx.Component]:
    """Decorate only top-level guide content in source order, executing each fence once."""
    output: list[rx.Component] = []
    section = ""
    index = 0
    while index < len(blocks):
        block = blocks[index]
        index += 1
        element = None
        if isinstance(block, HeadingBlock):
            if block.level == 3 and section == "FAQ":
                question = transformer.heading(block)
                answer = []
                while index < len(blocks):
                    child = blocks[index]
                    if isinstance(child, HeadingBlock) and child.level <= 3:
                        break
                    answer.append(transformer.transform_block(child))
                    index += 1
                element = rx.el.details(
                    rx.el.summary(
                        question,
                        rx.icon("chevron-down", size=17, aria_hidden=True),
                    ),
                    rx.el.div(*answer),
                    class_name="xy-guide-question",
                )
            else:
                section = _spans_to_plaintext(block.children)
        elif isinstance(block, TextBlock) and section == "Script path: export interactive HTML":
            steps = _example_steps(transformer, blocks, index - 1)
            if steps is not None:
                element, index = steps
        elif isinstance(block, ListBlock):
            if (
                block.ordered
                and section in _PROCEDURES
                and block.start == 1
                and all(
                    len(item.children) == 1 and isinstance(item.children[0], TextBlock)
                    for item in block.items
                )
            ):
                element = rx.el.ol(
                    *(transformer.transform_list_item(item) for item in block.items),
                    class_name="xy-guide-steps",
                    role="list",
                )
            elif not block.ordered and section in _DISCOVERY:
                element = _discovery_cards(block)
        elif isinstance(block, QuoteBlock) or (
            isinstance(block, DirectiveBlock)
            and block.name == "alert"
            and block.args == ("warning",)
        ):
            element = _callout(transformer, block)
        elif (
            isinstance(block, CodeBlock)
            and block.language == "text"
            and section in {"System overview", "Why it stays fast"}
        ):
            element = rx.el.figure(
                transformer.code_block(block), aria_label=section, class_name="xy-guide-frame"
            )
        elif (
            isinstance(block, TextBlock)
            and section == "Build a minimal reproduction"
            and _spans_to_plaintext(block.children) == "A useful report includes:"
            and index < len(blocks)
        ):
            checklist = blocks[index]
            if isinstance(checklist, ListBlock) and not checklist.ordered:
                element = _report_prompt(transformer, block, checklist)
                if element is not None:
                    index += 1
        if element is None:
            element = transformer.transform_block(block)
        if element is not None:
            output.append(element)
    return output
