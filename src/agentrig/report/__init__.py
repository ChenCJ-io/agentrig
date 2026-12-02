"""Terminal, Markdown, JUnit XML, and self-contained offline HTML reporters."""

from __future__ import annotations

from .html import render_diff_html, render_run_html
from .markdown import render_diff_markdown, render_junit_xml, render_run_markdown
from .terminal import render_diff_console, render_run_console

__all__ = [
    "render_diff_console",
    "render_diff_html",
    "render_diff_markdown",
    "render_junit_xml",
    "render_run_console",
    "render_run_html",
    "render_run_markdown",
]
