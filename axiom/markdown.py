"""Render generated study content as safe HTML for session views."""

import re

from markdown_it import MarkdownIt
from markupsafe import Markup

_renderer = MarkdownIt("js-default", {
    "html": False, "linkify": False, "typographer": False, "breaks": True,
})
_document_fence = re.compile(
    r"(?P<fence>`{3,}|~{3,})[ \t]*(?:markdown|md)[ \t]*\r?\n"
    r"(?P<body>.*?)\r?\n[ \t]*(?P=fence)[ \t]*",
    re.IGNORECASE | re.DOTALL,
)


def render_session_markdown(markdown: str | None) -> Markup:
    text = markdown or ""
    # Some model replies wrap the entire document in a Markdown fence.
    document = _document_fence.fullmatch(text.strip())
    if document:
        text = document["body"]
    return Markup(_renderer.render(text))
