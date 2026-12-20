"""Every Python snippet in spec/api/api-examples.md runs (spec/README.md).

The examples document the public surface; executing them makes API drift a
test failure instead of a stale page. Each block runs in a fresh namespace,
exactly as a reader would paste it.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

EXAMPLES = Path(__file__).resolve().parents[1] / "spec" / "api" / "api-examples.md"
BLOCKS = re.findall(r"```python\n(.*?)```", EXAMPLES.read_text(encoding="utf-8"), re.S)


def test_examples_file_has_snippets() -> None:
    assert len(BLOCKS) >= 20


@pytest.mark.parametrize("index", range(len(BLOCKS)))
def test_api_example_runs(index: int) -> None:
    exec(compile(BLOCKS[index], f"{EXAMPLES.name}[{index}]", "exec"), {"__name__": "__docs__"})
