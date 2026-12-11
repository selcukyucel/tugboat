"""Local conversion of Atlassian Document Format (ADF). No tracker connection."""

from __future__ import annotations

import re
from typing import Any

from tugboat import secretscan
from tugboat.errors import DataError
from tugboat.strict_json import parse_json
from tugboat.validate import require_int, require_object


_UNSAFE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069\ud800-\udfff]")


def _children(node: dict[str, Any]) -> list[dict[str, Any]]:
    children = node.get("content", [])
    if not isinstance(children, list) or any(not isinstance(child, dict) for child in children):
        raise DataError("invalid Jira document content")
    return children


def _inline(node: dict[str, Any]) -> str:
    parts = []
    for child in _children(node):
        kind = child.get("type")
        if not isinstance(kind, str):
            raise DataError("a Jira inline node must name its type")
        if kind == "hardBreak":
            parts.append("\n")
            continue
        if kind == "text":
            value = child.get("text")
        else:
            attrs = require_object(child.get("attrs"), "Jira inline attributes")
            field = {"mention": "text", "emoji": "shortName", "inlineCard": "url", "status": "text", "date": "timestamp"}.get(kind)
            value = attrs.get(field) if field else None
        if not isinstance(value, str) or not value or _UNSAFE.search(value):
            raise DataError("unsupported or invalid Jira inline content. Supply the visible text instead.")
        parts.append(value)
    return "".join(parts).strip()


def _blocks(node: dict[str, Any], *, source: str | None) -> list[str]:
    lines = []
    for child in _children(node):
        kind = child.get("type")
        if kind == "heading":
            attrs = require_object(child.get("attrs"), "Jira heading")
            level = require_int(attrs.get("level"), "Jira heading level", minimum=1, maximum=6)
            lines.append("#" * level + " " + _inline(child))
        elif kind in ("paragraph", "codeBlock"):
            text = _inline(child)
            if text:
                # Jira also uses a fully bold paragraph in place of a section heading.
                content = _children(child)
                bold = all(
                    isinstance(part.get("marks"), list)
                    and any(isinstance(mark, dict) and mark.get("type") == "strong" for mark in part["marks"])
                    for part in content
                )
                if source in ("section", "task-list") and bold:
                    lines.append(f"**{text}**")
                elif source in ("field", "section"):
                    # Preserve paragraphs even when the criteria also include lists.
                    lines.append("- " + " ".join(text.split()))
                else:
                    lines.append(text)
        elif kind in ("bulletList", "orderedList", "taskList", "panel", "blockquote"):
            lines.extend(_blocks(child, source=source))
        elif kind == "listItem":
            paragraphs, nested = [], []
            for item in _children(child):
                if item.get("type") == "paragraph":
                    paragraphs.append(_inline(item))
                else:
                    nested.extend(_blocks({"content": [item]}, source=source))
            text = " ".join(" ".join(paragraphs).split())
            if text:
                lines.append("- " + text)
            lines.extend(nested)
        elif kind == "taskItem":
            # Checked boxes never prove acceptance.
            attrs = require_object(child.get("attrs", {}), "Jira task attributes")
            mark = "x" if attrs.get("state") == "DONE" else " "
            lines.append(f"- [{mark}] " + " ".join(_inline(child).split()))
        elif kind == "rule":
            lines.append("")
        else:
            raise DataError("unsupported Jira document block. Supply the visible text instead.")
    return lines


def document_text(doc: dict[str, Any], *, source: str | None = None) -> str:
    if doc.get("type") != "doc" or "content" not in doc:
        raise DataError("expected a Jira document with type doc and content")
    require_int(doc.get("version"), "Jira document version", minimum=1, maximum=1)
    return "\n\n".join(_blocks(doc, source=source))


def criteria_text(text: str, source: str) -> str:
    """Leave plain Jira text alone. Never judge a raw document as one criterion."""
    if not re.match(r'\s*\{\s*["}]', text):
        return text
    doc = parse_json(text)
    return document_text(doc, source=source)


def comment_document(text: str) -> dict[str, Any]:
    """Convert headings and bullets. Keep other text literal, without active mentions."""
    if not text.strip() or _UNSAFE.search(text):
        raise DataError("the Jira comment must contain readable text")
    if secretscan.find(text):
        raise DataError("the Jira comment contains a possible secret")
    blocks: list[dict[str, Any]] = []
    for line in text.splitlines():
        if not line.strip():
            continue
        heading = re.fullmatch(r"(#{1,6}) (.+)", line)
        bullet = line.startswith("- ") and len(line) > 2
        words = heading[2] if heading else line[2:] if bullet else line
        content = [{"type": "text", "text": words}]
        if heading:
            blocks.append({"type": "heading", "attrs": {"level": len(heading[1])}, "content": content})
        elif bullet:
            if not blocks or blocks[-1]["type"] != "bulletList":
                blocks.append({"type": "bulletList", "content": []})
            blocks[-1]["content"].append({"type": "listItem", "content": [{"type": "paragraph", "content": content}]})
        else:
            blocks.append({"type": "paragraph", "content": content})
    return {"type": "doc", "version": 1, "content": blocks}
