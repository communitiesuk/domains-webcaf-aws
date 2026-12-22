"""Django's {# ... #} comments end at the line end, so a longer one is shown on the page as text."""

from pathlib import Path

import pytest

TEMPLATES = sorted((Path(__file__).resolve().parent.parent / "webcaf" / "webcaf" / "templates").rglob("*.html"))


@pytest.mark.parametrize("template", TEMPLATES, ids=lambda path: path.name)
def test_template_comments_close_on_the_line_they_open(template):
    for number, line in enumerate(template.read_text().splitlines(), start=1):
        if "{#" in line:
            assert "#}" in line[line.index("{#") :], (
                f"{template.name}:{number} use {{% comment %}} for a longer comment"
            )
