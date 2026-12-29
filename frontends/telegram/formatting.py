"""Telegram-specific formatting and chunking for Bot-API-sized messages.

The neutral output cleaning lives in ``formatting.markdown`` (the core);
``MessageSender`` handles MarkdownV2 + plain fallback. This module owns the
Telegram-specific MarkdownV2 escaping/sanitizing and the splitting of long
text into Bot-API-sized chunks.

``split_message`` has NO default length on purpose: the Telegram limit belongs
to ``telegram_config`` and is injected by the frontend (``MessageSender`` /
``TelegramChatView``). The core never reads a Telegram limit.
"""

from __future__ import annotations

#: Characters Telegram's MarkdownV2 parser reserves outside entities.
#: A backslash itself must also be escaped (see ``_RESERVED_WITH_BACKSLASH``).
_RESERVED = frozenset("_*[]()~`>#+-=|{}.!")
_RESERVED_WITH_BACKSLASH = _RESERVED | {"\\"}


def escape_markdown_v2(text: str) -> str:
    """Escape every MarkdownV2 reserved character in ``text``.

    Use this for plain/dynamic segments embedded in an intentionally formatted
    MarkdownV2 message. It does NOT preserve markup: use
    :func:`ensure_markdown_v2` when the input may already contain entities.
    """
    return "".join("\\" + ch if ch in _RESERVED_WITH_BACKSLASH else ch for ch in text)


def _escape_code(text: str) -> str:
    """Inside ``code``/``pre`` entities only backslash and backtick are special."""
    return text.replace("\\", "\\\\").replace("`", "\\`")


def _is_word(ch: str) -> bool:
    return ch.isalnum() or ch == "_"


def _is_escaped(text: str, index: int) -> bool:
    backslashes = 0
    index -= 1
    while index >= 0 and text[index] == "\\":
        backslashes += 1
        index -= 1
    return backslashes % 2 == 1


def _parse_link(text: str, start: int) -> tuple[int, str, str] | None:
    """Parse ``[label](url)`` starting at ``start``; return (end, label, url)."""
    k = start + 1
    label_end = -1
    while k < len(text):
        if text[k] == "\\":
            k += 2
            continue
        if text[k] == "\n":
            return None
        if text[k] == "]" and k + 1 < len(text) and text[k + 1] == "(":
            label_end = k
            break
        k += 1
    if label_end == -1:
        return None
    label = text[start + 1 : label_end]
    if not label:
        return None
    k = label_end + 2
    url_start = k
    depth = 1
    while k < len(text):
        if text[k] == "\\":
            k += 2
            continue
        if text[k] == "\n":
            return None
        if text[k] == "(":
            depth += 1
        elif text[k] == ")":
            depth -= 1
            if depth == 0:
                url = text[url_start:k]
                if not url:
                    return None
                return k + 1, label, url
        k += 1
    return None


# (opening sequence, closing sequence, MarkdownV2 output delimiter)
_MARKERS: tuple[tuple[str, str, str], ...] = (
    ("**", "**", "*"),  # CommonMark bold -> MarkdownV2 bold
    ("~~", "~~", "~"),  # CommonMark strikethrough -> MarkdownV2 strike
    ("||", "||", "||"),
    ("*", "*", "*"),
    ("_", "_", "_"),
    ("~", "~", "~"),
)


def _match_marker(text: str, start: int) -> tuple[int, str, str] | None:
    """Return (end, inner, marker) for an emphasis span starting at ``start``."""
    for open_seq, close_seq, marker in _MARKERS:
        if not text.startswith(open_seq, start):
            continue
        if start > 0 and _is_word(text[start - 1]):
            continue
        inner_start = start + len(open_seq)
        if inner_start >= len(text) or text[inner_start].isspace():
            continue
        search = inner_start
        while True:
            close = text.find(close_seq, search)
            if close == -1:
                break
            if _is_escaped(text, close):
                search = close + 1
                continue
            content = text[inner_start:close]
            end = close + len(close_seq)
            if (
                content
                and not content[0].isspace()
                and not content[-1].isspace()
                and not content.startswith(open_seq)
                and not content.endswith(close_seq)
                and "\n" not in content
                and (end >= len(text) or not _is_word(text[end]))
            ):
                return end, content, marker
            search = close + 1
    return None


def ensure_markdown_v2(text: str) -> str:
    """Return valid MarkdownV2 for arbitrary text while preserving markup.

    Plain reserved characters (``(``, ``)``, ``!``, ``.``, ``-``, ...) are
    escaped so Telegram accepts them literally. Common intentional entities
    (bold/italic/strike/spoiler, inline/fenced code, links, line-start
    blockquotes, and already-escaped sequences) are preserved; ``**bold**`` /
    ``~~strike~~`` are normalized to their MarkdownV2 forms.
    """
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\\":
            if i + 1 < n and text[i + 1] in _RESERVED_WITH_BACKSLASH:
                out.append(text[i : i + 2])
                i += 2
            else:
                out.append("\\\\")
                i += 1
            continue
        if text.startswith("```", i):
            close = text.find("```", i + 3)
            if close != -1 and close > i + 3:
                out.append("```" + _escape_code(text[i + 3 : close]) + "```")
                i = close + 3
                continue
            out.append("\\`")
            i += 1
            continue
        if ch == "`":
            close = text.find("`", i + 1)
            if close != -1 and close > i + 1 and "\n" not in text[i + 1 : close]:
                out.append("`" + _escape_code(text[i + 1 : close]) + "`")
                i = close + 1
                continue
            out.append("\\`")
            i += 1
            continue
        if ch == "[":
            link = _parse_link(text, i)
            if link is not None:
                end, label, url = link
                escaped_url = url.replace("\\", "\\\\").replace(")", "\\)")
                out.append(f"[{ensure_markdown_v2(label)}]({escaped_url})")
                i = end
                continue
            out.append("\\[")
            i += 1
            continue
        if ch == ">" and (i == 0 or text[i - 1] == "\n"):
            out.append(">")
            i += 1
            continue
        marker_match = _match_marker(text, i)
        if marker_match is not None:
            end, content, marker = marker_match
            out.append(f"{marker}{ensure_markdown_v2(content)}{marker}")
            i = end
            continue
        if ch in _RESERVED_WITH_BACKSLASH:
            out.append("\\" + ch)
        else:
            out.append(ch)
        i += 1
    return "".join(out)


def strip_markdown_v2(text: str) -> str:
    """Best-effort plain-text rendering for the fallback send path.

    Removes the legacy stripped markers (``*``, backtick, ``#``, ``_``) when
    unescaped, and unescapes MarkdownV2 backslash escapes so literal reserved
    characters survive intact. Intended only after a MarkdownV2 send failed.
    """
    out: list[str] = []
    i = 0
    while i < len(text):
        ch = text[i]
        if ch == "\\" and i + 1 < len(text) and text[i + 1] in _RESERVED_WITH_BACKSLASH:
            out.append(text[i + 1])
            i += 2
            continue
        if ch in "*`#_~":
            i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def split_message(text: str, max_len: int) -> list[str]:
    """Split long text into Telegram-friendly chunks at natural boundaries.

    ``max_len`` is REQUIRED: it comes from ``telegram_config`` and is injected
    by the Telegram frontend, so the core never owns a Bot-API limit.

    P5: Optimization opportunity — the current O(n) rfind loop could be replaced
    with a single regex split, but rfind is acceptable for typical response sizes.
    """
    if len(text) <= max_len:
        return [text]

    parts = []
    remaining = text
    total = (len(text) + max_len - 1) // max_len

    idx = 1
    while remaining:
        if len(remaining) <= max_len:
            parts.append(f"(parte {idx}/{total})\n{remaining}")
            break

        chunk = remaining[:max_len]
        split_at = max(
            chunk.rfind("\n\n"),
            chunk.rfind(". "),
            chunk.rfind("\n"),
            chunk.rfind(" "),
        )

        if split_at == -1 or split_at < max_len // 2:
            split_at = max_len

        chunk = remaining[: split_at + 1].rstrip()
        parts.append(f"(parte {idx}/{total})\n{chunk}")
        remaining = remaining[split_at + 1 :].lstrip()
        idx += 1

    return parts
