"""Tests for utility functions: clean_opencode_output, split_message,
_filter_stderr, _remove_tool_traces."""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from formatting.markdown import _filter_stderr, clean_opencode_output
from frontends.telegram.formatting import ensure_markdown_v2, split_message
from telegram_config import TELEGRAM_MAX_MESSAGE_LENGTH


class TestCleanOpencodeOutput:
    """Tests for clean_opencode_output()."""

    def test_removes_ansi_escape_codes(self):
        text = "\x1b[0mHello\x1b[0m World\x1b[91mError\x1b[0m"
        result = clean_opencode_output(text)
        assert "\x1b" not in result
        assert "Hello" in result
        assert "World" in result

    def test_removes_build_lines(self):
        text = "> build · deepseek-v4-pro\nHello"
        result = clean_opencode_output(text)
        assert "build ·" not in result
        assert "Hello" in result

    def test_removes_agent_header_lines(self):
        text = "> sdd-orchestrator · MiniMax-M3\n¡Hola! 👋"
        result = clean_opencode_output(text)
        assert "MiniMax-M3" not in result
        assert "sdd-orchestrator" not in result
        assert "¡Hola!" in result

    def test_double_clean_does_not_truncate_body(self):
        """Regression: when stderr header is appended after body, a second
        clean_opencode_output pass must NOT drop the body. Previously, the
        agent header (> sdd-orchestrator · MiniMax-M3) was not stripped by
        step 2, so step 8's `> trim` discarded everything before the header.
        """
        stdout = "Body content here."
        stderr = "\n> sdd-orchestrator · MiniMax-M3\n"
        first_pass = clean_opencode_output(stdout)
        from formatting.markdown import _assemble_response

        assembled = _assemble_response(first_pass, stderr)
        assert "Body content here." in assembled
        assert "MiniMax-M3" not in assembled

    def test_removes_tool_traces_single_line(self):
        text = '\u2699 notion_API-post-search {"filter": {}}\nResponse text'
        result = clean_opencode_output(text)
        assert "notion_API" not in result

    def test_collapses_multiple_newlines(self):
        text = "Hello\n\n\n\nWorld"
        result = clean_opencode_output(text)
        assert "\n\n\n\n" not in result


class TestSplitMessage:
    """Tests for split_message()."""

    def test_short_message_not_split(self):
        text = "Hello world"
        result = split_message(text, TELEGRAM_MAX_MESSAGE_LENGTH)
        assert len(result) == 1
        assert result[0] == "Hello world"

    def test_long_message_is_split(self):
        text = "x" * 5000
        result = split_message(text, TELEGRAM_MAX_MESSAGE_LENGTH)
        assert len(result) > 1

    def test_split_preserves_content(self):
        text = "Hello " * 1000
        result = split_message(text, TELEGRAM_MAX_MESSAGE_LENGTH)
        combined = "".join(result)
        assert "Hello" in combined


class TestFilterStderr:
    """Tests for _filter_stderr()."""

    def test_filters_info_lines(self):
        text = "[INFO] Starting bot\nReal output"
        result = _filter_stderr(text)
        assert isinstance(result, str)

    def test_passes_through_regular_text(self):
        text = "Regular output text"
        result = _filter_stderr(text)
        assert "Regular output text" in result


class TestEnsureMarkdownV2:
    """Tests for the MarkdownV2 sanitizer/escaping helper."""

    def test_escapes_plain_reserved_characters(self):
        assert ensure_markdown_v2("Hola (mundo)! 1. a-b") == ("Hola \\(mundo\\)\\! 1\\. a\\-b")

    def test_preserves_common_markdown_entities_and_code_fences(self):
        text = (
            "**bold** _italic_ `code` [doc](https://example.com)\n"
            "```python\ndef hello():\n    return 'world'\n```\n"
            "Plain get\\_user"
        )
        result = ensure_markdown_v2(text)
        assert result.startswith("*bold* _italic_ `code` [doc](https://example.com)\n")
        assert "```python\ndef hello():\n    return 'world'\n```" in result
        assert "Plain get\\_user" in result

    def test_snake_case_and_double_underscores_stay_literal(self):
        result = ensure_markdown_v2("foo_bar_baz __init__")
        assert result == "foo\\_bar\\_baz \\_\\_init\\_\\_"
