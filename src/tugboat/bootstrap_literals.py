"""Exclude source comments from literal evidence without changing citation lines."""

from pathlib import Path


def searchable(path: str, text: str) -> str:
    """Keep quoted API paths and similar literals. This is a lexical scan, not a parser."""
    suffix = Path(path).suffix.lower()
    if suffix in {".py", ".pyw", ".rb", ".sh"}:
        line_comments = ("#",)
        blocks = {}
    elif suffix == ".sql":
        line_comments = ("--",)
        blocks = {"/*": "*/"}
    else:
        line_comments = ("//", "#") if suffix == ".php" else ("//",)
        blocks = {"/*": "*/"}
        if suffix == ".vue":
            blocks["<!--"] = "-->"
    openings = tuple(blocks)
    nested = suffix in {".swift", ".kt", ".kts", ".scala", ".rs", ".dart", ".sql"}
    quotes = ('"""', "'''", '"', "'", "`")
    # A NUL cannot occur in screened text or search terms. It prevents a match
    # across a removed comment, even when the comment separates two identifiers.
    result = []
    closing = quote = ""
    depth = 0
    for line in text.split("\n"):
        start = i = 0
        while i < len(line):
            if closing:
                if line.startswith(closing, i):
                    i += len(closing)
                    depth -= 1
                    if depth == 0:
                        closing = ""
                        start = i
                elif nested and line.startswith("/*", i):
                    depth += 1
                    i += 2
                else:
                    i += 1
            elif quote:
                if line.startswith(quote, i):
                    i += len(quote)
                    quote = ""
                else:
                    i += 2 if line[i] == "\\" else 1
            elif line.startswith(line_comments, i):
                line = line[:i]
                break
            elif line.startswith(openings, i):
                result.append(line[start:i] + "\0")
                opening = next(marker for marker in blocks if line.startswith(marker, i))
                closing = blocks[opening]
                depth = 1
                i += len(opening)
            elif line[i] in "\"'`":
                quote = next(marker for marker in quotes if line.startswith(marker, i))
                i += len(quote)
            else:
                i += 1
        if not closing:
            result.append(line[start:])
        result.append("\n")
        if quote in ('"', "'"):
            quote = ""
    return "".join(result)
