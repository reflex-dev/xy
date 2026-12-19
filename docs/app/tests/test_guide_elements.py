"""Rich guide presentation keeps the source content and routing intact."""

from pathlib import Path

import reflex as rx
from reflex_docgen.markdown import parse_document
from xy_docs.guide_elements import render_guide_blocks
from xy_docs.markdown import XyDocsMarkdownTransformer

_DOCS = Path(__file__).resolve().parents[2]


def _render(source: str) -> list[rx.Component]:
    return render_guide_blocks(XyDocsMarkdownTransformer(), parse_document(source).blocks)


def test_steps_only_apply_to_procedures() -> None:
    """Numbered rules and choices stay ordinary ordered lists."""
    guide = (_DOCS / "integrations/matplotlib.md").read_text()
    procedure = _render(guide[guide.index("## Migration Path") :])
    assert "xy-guide-steps" in str(procedure)
    assert "Install the Matplotlib extra" in str(procedure)
    regular = _render("## Three composition rules\n\n1. First rule\n2. Second rule")
    assert "xy-guide-steps" not in str(regular)
    assert regular[-1].tag == "ol"


def test_cards_preserve_every_link_and_the_surrounding_sentence() -> None:
    """One list item can lead to two different guides without nested links."""
    intro = (_DOCS / "index.md").read_text()
    cards = _render(intro[intro.index("## Start here") : intro.index("## Why XY")])[-1]
    assert cards.tag == "ul" and len(cards.children) == 5
    assert all(child.tag == "li" for child in cards.children)
    install = str(cards.children[1])
    assert "xy-guide-card-multi" in install
    assert (
        install.index("Install XY") < install.index("and build") < install.index("your first chart")
    )
    assert "/docs/xy/overview/installation/" in install
    assert "/docs/xy/overview/first-chart/" in install
    regular = _render("## Examples\n\n- [Example](/example/)")
    assert "xy-guide-card" not in str(regular)


def test_faq_preserves_question_anchors_and_stops_at_next_section() -> None:
    """FAQ answers remain in the document and unrelated headings stay ordinary."""
    rendered = _render(
        "## FAQ\n\n### Why now?\n\nFirst reply.\n\nSecond paragraph.\n\n"
        "### What changed?\n\nSee [changes](/changes/).\n\n## Examples\n\n### Example heading"
    )
    questions = [element for element in rendered if element.tag == "details"]
    assert len(questions) == 2
    assert all(question.children[0].tag == "summary" for question in questions)
    assert 'id:"why-now?"' in str(questions[0])
    assert "First reply." in str(questions[0]) and "Second paragraph." in str(questions[0])
    assert "/changes/" in str(questions[1])
    assert "Example heading" in str(rendered[-1])


def test_warning_and_note_preserve_existing_copy_and_links() -> None:
    """Keep authored warnings visible and the early alpha badge in reading order."""
    intro = (_DOCS / "index.md").read_text()
    warning = _render(intro[intro.index("~~~md alert warning") : intro.index("## Start here")])[0]
    assert warning.tag == "aside"
    assert str(warning).count("Early alpha.") == 1
    assert "XY is pre-1.0" in str(warning)
    assert "/docs/xy/api-reference/limitations-and-alpha-status/" in str(warning)
    note = _render("> See [the line chart guide](/docs/xy/charts/line-chart/).")[0]
    assert note.tag == "aside" and "/docs/xy/charts/line-chart/" in str(note)


def test_frame_preserves_architecture_diagram_and_ordinary_text_fences() -> None:
    """Reuse the original code renderer within diagram frames."""
    source = "~~~text\nChart\n  |\n  v\nCanvas\n~~~"
    frame = _render("## System overview\n\n" + source)[-1]
    assert frame.tag == "figure"
    assert "Chart" in str(frame) and "Canvas" in str(frame)
    assert _render("## Examples\n\n" + source)[-1].tag != "figure"


def test_report_checklist_copies_authored_items_and_uses_existing_issue_route() -> None:
    """Copy all eight original items with code spans and wrapped lines intact."""
    help_text = (_DOCS / "guides/getting-help.md").read_text()
    content = help_text[
        help_text.index("## Build a minimal reproduction") : help_text.index("## Report version")
    ]
    prompt = next(item for item in _render(content) if item.tag == "section")
    assert "https://github.com/reflex-dev/xy/issues/new" in str(prompt)
    assert "Copy report checklist" in str(prompt)
    copy = prompt.children[0].children[-1].children[0]
    copied = copy.custom_attrs["data-xy-code-copy-text"]
    authored = content[
        content.index("A useful report includes:") : content.index("Attach a screenshot")
    ]
    assert copied == authored.strip().replace("\n  ", " ")
    assert len(prompt.children[-1].children) == 8


def test_first_chart_groups_only_adjacent_instructions_and_examples() -> None:
    """Keep both alternatives and every original code sample in reading order."""
    source = (_DOCS / "overview/first-chart.md").read_text()
    rendered = _render(source[source.index("## Script path") : source.index("## What each part")])
    steps = [block for block in rendered if block.tag == "ol"]
    assert len(steps) == 1 and len(steps[0].children) == 3
    assert "first_chart.py" in str(steps[0].children[0])
    assert "python first_chart.py" in str(steps[0].children[1])
    assert "This is the chart it produces" in str(steps[0].children[2])
    assert "Notebook path" not in str(steps[0])
    assert "Notebook path" in str(rendered)
