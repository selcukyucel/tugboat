"""Render one verified bootstrap inventory without scanning or publishing."""

import os
import re
from contextlib import ExitStack
from pathlib import Path

from tugboat import apprepo, reportpage as page, secretscan
from tugboat.errors import DataError, TugError
from tugboat.gitrun import git
from tugboat.validate import require_choice, require_exact_fields, require_list, require_object, require_text, require_unique

TEMPLATE = Path(__file__).parent / "skills/tug-bootstrap/assets/review.html"
SECTIONS = {"start": "Start here", "architecture": "Architecture", "patterns": "Coding style and patterns",
            "risks": "Risks and checks", "decisions": "Decisions and gaps"}


def _text(value: object, label: str) -> str:
    text = require_text(value, label, 16000)
    if not page.clean(text).strip() or secretscan.find(text) or secretscan.looks_like_transcript(text):
        raise DataError(f"Check {label} for hidden or sensitive text")
    return text


def render(draft: object) -> tuple[str, str]:
    data = require_object(draft, "guide")
    require_exact_fields(data, required=frozenset({"scope", "revision", "slug", "modules", "gaps", *SECTIONS}), label="guide")
    rows = []
    for raw in require_list(data["modules"], "modules", minimum=1, maximum=1000):
        item = require_object(raw, "module")
        require_exact_fields(item, required=frozenset({"name", "coverage", "detail"}), label="module")
        coverage = require_choice(item["coverage"], "coverage", frozenset({"reviewed", "partial", "unavailable", "excluded"}))
        rows.append((_text(item["name"], "module name"), coverage, _text(item["detail"], "evidence or gap")))
    require_unique([row[0] for row in rows], "modules")
    gaps = tuple(_text(gap, "gap") for gap in require_list(data["gaps"], "gaps", maximum=1000))
    reviewed = sum(row[1] == "reviewed" for row in rows)
    status = "partial" if gaps or reviewed != len(rows) else "complete"
    meta = {"TITLE": "Developer guide", "STATUS": f"Local draft · {status} · {reviewed}/{len(rows)} reviewed",
            "SCOPE": _text(data["scope"], "scope"), "REVISION": require_text(data["revision"], "revision", 64)}
    blocks: list[page.Block] = [page.Heading(1, meta["TITLE"]), page.Text(f'{meta["STATUS"]} · {meta["SCOPE"]}'),
                                page.Text("Revision " + meta["REVISION"])]
    values = {key: page.html_text(value) for key, value in meta.items()}
    for key, heading in SECTIONS.items():
        section: list[page.Block] = [page.Text(_text(data[key], key))]
        if key == "architecture":
            section.append(page.Table(("Module", "Coverage", "Evidence or gap"), tuple(rows)))
        if key == "decisions" and gaps:
            section.append(page.Bullets(gaps))
        blocks.extend([page.Heading(2, heading), *section])
        values[key.upper()] = page.html_blocks(section)

    try:
        template = TEMPLATE.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as error:
        raise TugError("Cannot read the guide template. Keep the guide in chat.") from error
    ids = re.findall(r' id="([^"]+)"', template)
    links = re.findall(r'href="#([^"]+)"', template)
    markers = re.findall(r"{{(.*?)}}", template)
    if (sorted(links) != sorted(["report", *SECTIONS]) or any(ids.count(link) != 1 for link in links)
            or sorted(markers) != sorted([*values, "TITLE"])):
        raise DataError("Invalid guide navigation or template fields")
    return page.to_markdown(blocks), re.sub(r"{{(.*?)}}", lambda match: values[match[1]], template)


def write(repo: Path, draft: object) -> tuple[Path, Path]:
    data = require_object(draft, "guide")
    markdown, html = render(data)
    slug = require_text(data["slug"], "slug", 80)
    revision = data["revision"]
    if not re.fullmatch("[a-z][a-z0-9-]*", slug) or not re.fullmatch("[0-9a-f]{40}|[0-9a-f]{64}", revision):
        raise DataError("Use a lowercase guide slug and a full commit hash")
    if git("rev-parse", "--verify", revision + "^{commit}", cwd=repo) != revision:
        raise DataError("Unknown guide commit")
    folder = apprepo.local_folder(repo) / "capture/bootstrap" / revision
    paths = folder / f"{slug}.html", folder / f"{slug}.md"
    for path in paths:
        relative = path.relative_to(repo).as_posix()
        if git("ls-files", "--", relative, cwd=repo) or git("check-ignore", "--", relative, cwd=repo) != relative:
            raise TugError("Keep the guide in chat. Both paths must be ignored and untracked.")
    # Pin each directory while opening its children. Never follow links or replace a draft.
    try:
        with ExitStack() as stack:
            fd = os.open(repo, os.O_RDONLY | os.O_DIRECTORY)
            stack.callback(os.close, fd)
            for part in folder.relative_to(repo).parts:
                try:
                    os.mkdir(part, 0o700, dir_fd=fd)
                except FileExistsError:
                    pass
                fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                stack.callback(os.close, fd)
            created = []
            try:
                for path, content in zip(paths, (html, markdown)):
                    file = os.open(path.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=fd)
                    created.append(path.name)
                    with os.fdopen(file, "w", encoding="utf-8") as handle:
                        handle.write(content)
            except (OSError, UnicodeError, KeyboardInterrupt):
                for name in created:
                    os.unlink(name, dir_fd=fd)
                raise
    except (OSError, UnicodeError) as error:
        raise TugError(f"Cannot save the guide safely. Keep it in chat. {error}") from error
    return paths
