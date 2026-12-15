"""The check before an agent's tool call: `tug hook pre-tool-use`.

The agent tool sends what it is about to do. This module answers allow,
ask, or deny. Three things are checked:

1. A secret. Text the agent is about to write, or a shell command it is
   about to run, that holds a secret pattern is denied.
2. A protected path. A change to a file that the compiled list protects is
   asked about on Claude Code, which can ask the developer, and denied on
   Copilot.
3. Git. A force push to a shared branch, a hard reset on one, and the
   deletion or forced move of one are denied.
4. The tracker. An agent writes comments to Jira or a GitHub issue and
   nothing else. Each comment is asked about on Claude Code, so the
   developer confirms every post, and denied on Copilot, which cannot ask.
   A transition, an assignment, a changed field, and a new or deleted
   issue are denied everywhere. This holds for the tracker tools of the
   agent tool's connections and for the `gh`, `jira`, and `acli` commands.

A shell command is checked only for the writes this module can recognise:
redirects, and a list of commands that change files. A script that writes a
file by another route is not seen. A hook is a guard, not a security
boundary.

Everything here must be fast and must not raise for odd input. The caller
turns any error into a denial.
"""

from __future__ import annotations

import os
import re
import shlex
from collections.abc import Callable
from pathlib import Path
from typing import Any, NamedTuple

from tugboat import globmatch, paths, permissions, secretscan

ALLOW, ASK, DENY = "allow", "ask", "deny"
CLAUDE, COPILOT = "claude-code", "copilot"

# Tool names, as the agent tools send them. Copilot sends its patch tool as "Edit" and its shell as "Bash".
_WRITE_TOOL = re.compile(r"edit|write|create|patch|replace|notebook", re.IGNORECASE)
_SHELL_TOOL = re.compile(r"bash|shell|terminal|command|exec", re.IGNORECASE)
# The names under which the agent tools send a path. Claude Code: `file_path`, `notebook_path`. Copilot in VS Code: `path`.
# The text to write has many names (`content`, `new_string`, `file_text`, ...), so it is not found by name: see _written_texts.
_PATH_KEYS = ("file_path", "notebook_path", "path", "filePath")
_NOT_WRITTEN = frozenset({"description", "explanation", "reason", "mode", "encoding", "language"})
_PATCH_FILE = re.compile(r"^\*\*\* (?:Add File|Update File|Delete File|Move to): (.+)$")

# Shell commands that change the files they are given.
_WRITES_ALL = frozenset({"rm", "rmdir", "unlink", "touch", "mkdir", "chmod", "chown", "chgrp", "truncate", "mv", "shred"})
_WRITES_LAST = frozenset({"cp", "ln", "install", "rsync", "scp"})
_REMOVES = frozenset({"rm", "rmdir", "unlink", "mv", "shred"})  # these also hit what lies beneath a folder
_GIT_PATH_COMMANDS = frozenset({"rm", "mv", "clean", "restore", "checkout", "apply"})
_PREFIXES = frozenset({"sudo", "command", "env", "time", "nohup", "exec", "builtin"})
_SEPARATORS = frozenset({";", "&&", "||", "|", "&", "|&", "(", ")", ";;"})
_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_FORCE_SHORT = re.compile(r"^-[A-Za-z]*f[A-Za-z]*$")
SHARED_PREFIXES = ("release/",)
SHARED_ALWAYS = ("main", "master", "develop")


class Decision(NamedTuple):
    action: str  # "allow", "ask", or "deny"
    reason: str = ""


def surface_of(payload: dict[str, Any]) -> str:
    """Codex can supply a transcript path too. Use the installed adapter first."""
    if payload.get("_tug_codex"):
        return "codex"
    return CLAUDE if isinstance(payload.get("transcript_path"), str) else COPILOT


def kind_of(tool: object) -> str | None:
    """ "tracker" for a tool that writes to the tracker, "write" for a tool that changes files, "shell" for one that runs commands, None for the rest."""
    if not isinstance(tool, str):
        return None
    if tracker_action(tool) in {COMMENT, TRACKER_WRITE, TRACKER_UNKNOWN}:
        return "tracker"
    if _SHELL_TOOL.search(tool):
        return "shell"
    if _WRITE_TOOL.search(tool):
        return "write"
    return None


# ------------------------------------------------------------ what a write holds


def _patch_parts(patch: str) -> tuple[list[str], list[str]]:
    """The files a patch text touches, and the lines it adds."""
    files, added = [], []
    for line in patch.splitlines():
        found = _PATCH_FILE.match(line)
        if found:
            files.append(found.group(1).strip())
        elif line.startswith("+") and not line.startswith("+++"):
            added.append(line[1:])
    return files, added


def _written_texts(value: object, key: str = "") -> list[str]:
    """Every text in a write tool's input that could end up in a file.

    The names differ from tool to tool, and a new tool brings new ones. So
    every text counts, apart from a path, a description, and the old text an
    edit replaces: taking a secret out of a file must stay possible.
    """
    lowered = key.lower()
    if key in _PATH_KEYS or lowered.startswith("old") or lowered in _NOT_WRITTEN:
        return []
    if isinstance(value, str):
        return [value] if value else []
    if isinstance(value, dict):
        return [text for name, item in value.items() if isinstance(name, str) for text in _written_texts(item, name)]
    if isinstance(value, list):
        return [text for item in value for text in _written_texts(item, key)]
    return []


def write_parts(tool_input: object) -> tuple[list[str], list[str]]:
    """The paths a write tool is about to change, and the text it is about to write."""
    if isinstance(tool_input, str):
        files, added = _patch_parts(tool_input)
        return files, ["\n".join(added)] if added else []
    if not isinstance(tool_input, dict):
        return [], []
    targets = [tool_input[key] for key in _PATH_KEYS if isinstance(tool_input.get(key), str)]
    texts = []
    for key, value in tool_input.items():
        if isinstance(value, str) and "*** Begin Patch" in value:
            files, added = _patch_parts(value)  # a patch text inside a field: its files count, and only its added lines
            targets.extend(files)
            texts.append("\n".join(added))
        elif isinstance(key, str):
            texts.extend(_written_texts(value, key))
    return targets, texts


# ------------------------------------------------------------ the tracker

COMMENT, TRACKER_WRITE, TRACKER_READ, TRACKER_UNKNOWN = "comment", "tracker-write", "tracker-read", "tracker-unknown"
# A tool is the tracker's when its name holds one of these words, as the tools of the GitHub and Atlassian connections are named:
# mcp__github__add_issue_comment, mcp__atlassian__addCommentToJiraIssue, jira_transition_issue, github-mcp-server-list_issues.
_TRACKER_NOUNS = frozenset({"issue", "issues", "jira", "ticket", "tickets", "epic", "epics", "workitem", "workitems"})
_PROJECT_ITEM = frozenset({"item", "items", "field", "fields", "write"})  # a GitHub project's item or field: its status column is a transition
_COMMENT_NOUNS = frozenset({"comment", "comments", "reply"})
_COMMENT_VERBS = frozenset({"add", "create", "post", "update", "edit", "write", "reply", "put"})
_WRITE_VERBS = frozenset({
    "add", "create", "post", "update", "edit", "write", "set", "assign", "unassign", "transition", "move", "delete", "remove",
    "close", "reopen", "link", "unlink", "label", "labels", "change", "patch", "put", "rank", "worklog", "archive", "lock",
    "unlock", "pin", "unpin", "transfer", "convert", "mark", "upload", "attach", "clone", "merge", "batch",
})  # fmt: skip
_READ_VERBS = frozenset({"get", "list", "search", "read", "lookup", "fetch", "find", "query", "view", "show", "describe", "count"})
_REMOVE_VERBS = frozenset({"delete", "remove"})
_COMMENT_TARGET_KEYS = (("issueIdOrKey", "issue_key", "issueKey", "issue_id", "issueId", "key"), ("owner", "repo", "issue_number", "issueNumber"))
_COMMENT_BODY_KEYS = ("body", "comment", "commentBody", "text", "content")
_CAMEL = re.compile(r"([a-z0-9])([A-Z])")


def _name_words(tool: str) -> list[str]:
    return [word for word in re.split(r"[^a-z0-9]+", _CAMEL.sub(r"\1 \2", tool).lower()) if word]


def tracker_action(tool: object) -> str | None:
    """What a tool does to the tracker, from its name: a comment, another write, a read, or not known. None for a tool that is not the tracker's."""
    if not isinstance(tool, str):
        return None
    words = set(_name_words(tool))
    project = bool({"project", "projects"} & words) and bool(_PROJECT_ITEM & words)
    if not (_TRACKER_NOUNS & words or project):
        return None
    if _COMMENT_NOUNS & words and _COMMENT_VERBS & words and not _REMOVE_VERBS & words:
        return COMMENT
    if _WRITE_VERBS & words:
        return TRACKER_WRITE
    if _READ_VERBS & words:
        return TRACKER_READ
    return TRACKER_UNKNOWN


def _comment_target(tool_input: object) -> str:
    """Where a comment goes, as the tool's input names it: SHOP-123 or owner/name#311. Empty when it does not say."""
    if not isinstance(tool_input, dict):
        return ""
    for key in _COMMENT_TARGET_KEYS[0]:
        value = tool_input.get(key)
        if isinstance(value, (str, int)) and str(value).strip():
            return str(value).strip()[:100]
    owner, repo = tool_input.get("owner"), tool_input.get("repo")
    number = tool_input.get("issue_number", tool_input.get("issueNumber"))
    if isinstance(owner, str) and isinstance(repo, str) and isinstance(number, (str, int)):
        return f"{owner}/{repo}#{number}"[:100]
    return ""


def _comment_text(tool_input: object) -> str:
    if not isinstance(tool_input, dict):
        return ""
    for key in _COMMENT_BODY_KEYS:
        value = tool_input.get(key)
        if isinstance(value, dict) and value.get("type") == "doc":
            from tugboat import jira

            return jira.document_text(value)
        if isinstance(value, str) and value.strip():
            return value
    return ""


def _comment_decision(surface: str, target: str, start: str) -> Decision:
    where = f" on {target}" if target else ""
    if surface == CLAUDE:
        shown = f' It begins: "{start}"' if start else ""
        return Decision(ASK, f"Tugboat: this posts one comment{where} in the tracker, where the team reads it. The developer confirms each comment.{shown}")
    return Decision(DENY, f"Tugboat: an agent does not post to the tracker here, because this agent tool cannot ask the developer to confirm each comment. Show the developer the comment and where it goes{where}; they post it themselves.")


_TRACKER_DENIED = (
    "The agent writes comments to the tracker and nothing else: no transition, no assignment, no changed field, and no new or "
    "deleted issue. Tell the developer what you would change; they change it in the tracker."
)


def _tracker_decision(surface: str, action: str, tool: str, tool_input: object) -> Decision:
    from tugboat.errors import DataError

    try:
        comment = _comment_text(tool_input) if action == COMMENT else ""
    except DataError:
        return Decision(DENY, "Tugboat cannot preview this Jira document. Supply a readable comment.")
    # Scan both the individual fields and the visible text across formatting boundaries.
    findings = [found for text in _written_texts(tool_input) for found in secretscan.find(text)]
    if comment:
        findings.extend(secretscan.find(comment))
    if findings:
        return _secret_decision(findings, "what would be sent to the tracker")
    if action == COMMENT:
        line = " ".join(comment.split())
        start = line if len(line) <= 160 else line[:157] + "..."
        return _comment_decision(surface, _comment_target(tool_input), start)
    if action == TRACKER_UNKNOWN:
        what = f"Tugboat: whether the tracker tool {tool} only reads cannot be told from its name."
        if surface == CLAUDE:
            return Decision(ASK, f"{what} The developer decides. {_TRACKER_DENIED}")
        return Decision(DENY, f"{what} {_TRACKER_DENIED}")
    return Decision(DENY, f"Tugboat: {tool} changes the tracker. {_TRACKER_DENIED}")


_GH_ISSUE_WRITES = frozenset({"create", "edit", "close", "reopen", "delete", "transfer", "pin", "unpin", "lock", "unlock", "develop"})
_GH_API_WRITES = frozenset({"-f", "-F", "--field", "--raw-field", "--input"})
_GH_COMMENTS_ENDPOINT = re.compile(r"(?:^|/)repos/[^/]+/[^/]+/issues/\d+/comments/?$")
_JIRA_ISSUE_WRITES = frozenset({"create", "edit", "move", "assign", "delete", "link", "unlink", "clone", "worklog", "watch"})
_ACLI_WRITES = frozenset({"create", "edit", "transition", "assign", "delete", "link", "clone", "archive", "create-bulk"})


_GH_API_VALUE_OPTIONS = frozenset({"-X", "--method", "-f", "-F", "--field", "--raw-field", "-H", "--header", "--input", "-q", "--jq", "-t", "--template", "--hostname", "-p", "--preview", "--cache"})


def _gh_api_endpoint(rest: list[str]) -> str:
    """The endpoint of `gh api`: its first word that is neither an option nor an option's value."""
    skip = False
    for word in rest[1:]:
        if skip:
            skip = False
        elif word in _GH_API_VALUE_OPTIONS:
            skip = True
        elif not word.startswith("-"):
            return word
    return ""


def shell_tracker_action(command: str) -> str | None:
    """What a shell command does to the tracker through `gh`, `jira`, or `acli`: a comment, another write, or nothing it recognises."""
    found = None
    for segment in _segments(_tokens(command)):
        words = _command_words(segment)
        if not words:
            continue
        program, rest = os.path.basename(words[0]), words[1:]
        plain = [word for word in rest if not word.startswith("-")]
        action = None
        if program == "gh" and plain[:1] == ["issue"] and len(plain) > 1:
            action = COMMENT if plain[1] == "comment" and not {"--delete-last", "--edit-last"} & set(rest) else (TRACKER_WRITE if plain[1] in _GH_ISSUE_WRITES or plain[1] == "comment" else None)
        elif program == "gh" and plain[:1] == ["project"] and len(plain) > 1 and plain[1].startswith(("item-", "field-")) and plain[1] != "item-list" and plain[1] != "field-list":
            action = TRACKER_WRITE
        elif program == "gh" and plain[:1] == ["api"] and len(plain) > 1:
            method = next((rest[index + 1].upper() for index, word in enumerate(rest[:-1]) if word in {"-X", "--method"}), None)
            method = method or next((word.split("=", 1)[1].upper() for word in rest if word.startswith("--method=")), None)
            writes = method not in (None, "GET") or bool(_GH_API_WRITES & set(rest)) or any(word.startswith(("--field=", "--raw-field=", "--input=")) for word in rest)
            endpoint = _gh_api_endpoint(rest)
            if endpoint == "graphql" and any("mutation" in word for word in rest):
                action = TRACKER_WRITE
            elif writes and "/issues" in endpoint:
                action = COMMENT if _GH_COMMENTS_ENDPOINT.search(endpoint) and method in (None, "POST") else TRACKER_WRITE
        elif program == "jira" and plain[:1] == ["issue"] and len(plain) > 1:
            if plain[1] == "comment":
                action = COMMENT if plain[2:3] == ["add"] else None
            elif plain[1] in _JIRA_ISSUE_WRITES:
                action = TRACKER_WRITE
        elif program == "acli" and plain[:2] == ["jira", "workitem"] and len(plain) > 2:
            if plain[2] == "comment":
                action = COMMENT if plain[3:4] == ["create"] else (TRACKER_WRITE if plain[3:4] in (["update"], ["delete"]) else None)
            elif plain[2] in _ACLI_WRITES:
                action = TRACKER_WRITE
        if action == TRACKER_WRITE:
            return TRACKER_WRITE
        found = found or action
    return found


def repo_relative(repo: Path, cwd: str, given: str) -> str | None:
    """A path as the tool gave it, from the top of the repo. None when it is outside the repo."""
    absolute = os.path.normpath(os.path.join(cwd, os.path.expanduser(given)))
    top = os.fspath(repo)
    for candidate in (absolute, os.path.realpath(absolute)):
        for base in (top, os.path.realpath(top)):
            if candidate == base:
                return ""
            if candidate.startswith(base.rstrip("/") + "/"):
                return candidate[len(base.rstrip("/")) + 1 :]
    return None


def in_tug_home(cwd: str, given: str) -> bool:
    """True for a path inside Tugboat's own folder on this machine, where the team repo clone and the task records are."""
    absolute = os.path.normpath(os.path.join(cwd, os.path.expanduser(given)))
    home = os.fspath(paths.tug_home())
    for candidate in (absolute, os.path.realpath(absolute)):
        for base in (os.path.normpath(home), os.path.realpath(home)):
            if candidate == base or candidate.startswith(base.rstrip("/") + "/"):
                return True
    return False


# ------------------------------------------------------------ shell commands


_WORD_BREAKS = frozenset(" \t\n;&|()<>")


def _without_comments(command: str) -> str:
    """The command without its comments, as a POSIX shell reads them.

    A comment starts with a `#` at the start of a word, outside quotes, and
    ends at the end of its line. A `#` inside a word, such as the one in the
    story key `acme/shop-ios#311`, starts none. The next line is still read.
    """
    kept: list[str] = []
    quote = None
    index = 0
    while index < len(command):
        character = command[index]
        if quote is None and character == "#" and (index == 0 or command[index - 1] in _WORD_BREAKS):
            end = command.find("\n", index)
            if end == -1:
                break
            index = end
            continue
        kept.append(character)
        if character == "\\" and quote != "'" and index + 1 < len(command):
            kept.append(command[index + 1])
            index += 2
            continue
        if quote is None and character in "'\"":
            quote = character
        elif character == quote:
            quote = None
        index += 1
    return "".join(kept)


def _tokens(command: str) -> list[str]:
    text = _without_comments(command).replace("\n", " ; ")
    try:
        lexer = shlex.shlex(text, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        lexer.commenters = ""  # comments are gone already. Here a `#` inside a word would start one.
        return list(lexer)
    except ValueError:
        return text.split()  # an open quote: fall back to plain words


def _segments(tokens: list[str]) -> list[list[str]]:
    parts: list[list[str]] = [[]]
    for token in tokens:
        if token in _SEPARATORS:
            parts.append([])
        else:
            parts[-1].append(token)
    return [part for part in parts if part]


def _is_redirect(token: str) -> bool:
    return ">" in token and all(character in "<>|&" for character in token)


def _command_words(segment: list[str]) -> list[str]:
    """The segment without leading `NAME=value` words and words like `sudo`."""
    words = [token for token in segment]
    while words and (_ASSIGNMENT.match(words[0]) or os.path.basename(words[0]) in _PREFIXES):
        words.pop(0)
    return words


def _operands(words: list[str]) -> list[str]:
    """The words after the command that are not options or redirects."""
    result = []
    skip = False
    for word in words[1:]:
        if skip:
            skip = False
            continue
        if _is_redirect(word):
            skip = True
            continue
        if word == "--":
            continue
        if word.startswith("-") and len(word) > 1:
            continue
        result.append(word)
    return result


def shell_writes(command: str) -> list[tuple[str, bool]]:
    """The paths a shell command writes, as far as this module can tell. The flag is True for a removal."""
    found: list[tuple[str, bool]] = []
    for segment in _segments(_tokens(command)):
        for index, token in enumerate(segment[:-1]):
            if _is_redirect(token) and not token.endswith("&"):
                target = segment[index + 1]
                if target != "/dev/null" and not target.lstrip("&").isdigit() and target != "-":
                    found.append((target, False))
        words = _command_words(segment)
        if not words:
            continue
        name = os.path.basename(words[0])
        operands = _operands(words)
        options = [word for word in words[1:] if word.startswith("-")]
        if name in _WRITES_ALL:
            found.extend((operand, name in _REMOVES) for operand in operands)
        elif name in _WRITES_LAST and operands:
            found.append((operands[-1], False))
        elif name == "tee":
            found.extend((operand, False) for operand in operands)
        elif name in {"sed", "gsed"} and any(option.startswith("-i") or option == "--in-place" or option.startswith("--in-place=") for option in options):
            found.extend((operand, False) for operand in operands[1:] or operands)
        elif name == "perl" and any(re.fullmatch(r"-[A-Za-z0-9]*i[A-Za-z0-9.]*", option) for option in options):
            found.extend((operand, False) for operand in operands[1:] or operands)
        elif name == "dd":
            found.extend((word[3:], False) for word in words[1:] if word.startswith("of="))
        elif name == "git":
            sub, rest = _git_subcommand(words)
            if sub in _GIT_PATH_COMMANDS:
                found.extend((operand, sub in {"rm", "mv", "clean"}) for operand in _operands([sub, *rest]))
    return found


def _git_subcommand(words: list[str]) -> tuple[str | None, list[str]]:
    """The git subcommand and what follows it, with git's own options skipped."""
    index = 1
    while index < len(words):
        word = words[index]
        if word in {"-C", "-c", "--git-dir", "--work-tree", "--namespace"}:
            index += 2
        elif word.startswith("-"):
            index += 1
        else:
            return word, words[index + 1 :]
    return None, []


def _git_folder(words: list[str], cwd: str) -> str:
    for index, word in enumerate(words[:-1]):
        if word == "-C":
            return os.path.normpath(os.path.join(cwd, words[index + 1]))
    return cwd


def is_shared(branch: str | None, shared: tuple[str, ...]) -> bool:
    if not branch:
        return False
    name = branch[len("refs/heads/") :] if branch.startswith("refs/heads/") else branch
    return name in shared or name in SHARED_ALWAYS or name.startswith(SHARED_PREFIXES)


def git_problem(command: str, cwd: str, shared: tuple[str, ...], current_branch: Callable[[str], str | None]) -> str | None:
    """Why a shell command is a forbidden git action on a shared branch, or None."""
    for segment in _segments(_tokens(command)):
        words = _command_words(segment)
        if not words or os.path.basename(words[0]) != "git":
            continue
        sub, rest = _git_subcommand(words)
        folder = _git_folder(words, cwd)
        options = [word for word in rest if word.startswith("-")]
        operands = [word for word in rest if not word.startswith("-")]
        forced = any(option in {"--force", "--mirror", "--force-if-includes"} or option.startswith("--force-with-lease") or _FORCE_SHORT.match(option) for option in options)
        if sub == "push":
            deleting = any(option in {"--delete", "-d"} for option in options)
            if any(option in {"--mirror", "--all"} for option in options) and forced:
                return "it force-pushes every branch, shared branches among them"
            refs = operands[1:]  # the first operand is the remote
            if not refs:
                refs = ["HEAD"]
            for ref in refs:
                plus = ref.startswith("+")
                source, colon, target = ref.lstrip("+").partition(":")
                name = target if colon else source
                if name in {"HEAD", "@"} or (not colon and not name):
                    name = current_branch(folder) or ""
                name = name.removeprefix("refs/heads/")
                if not is_shared(name, shared):
                    continue
                if colon and not source:
                    return f"it deletes the shared branch '{name}' on the remote"
                if deleting:
                    return f"it deletes the shared branch '{name}' on the remote"
                if forced or plus:
                    return f"it force-pushes to the shared branch '{name}'"
        elif sub == "reset" and "--hard" in options:
            branch = current_branch(folder)
            if is_shared(branch, shared):
                return f"it is a hard reset on the shared branch '{branch}'"
        elif sub == "branch":
            plain_delete = any(option in {"-d", "--delete"} for option in options)
            if "-D" in options or (plain_delete and forced):
                for name in operands:
                    if is_shared(name, shared):
                        return f"it deletes the shared branch '{name}' by force"
            elif forced and operands and is_shared(operands[0], shared):
                return f"it moves the shared branch '{operands[0]}' to another commit by force"
        elif sub in {"checkout", "switch"}:
            for index, word in enumerate(rest[:-1]):
                if word in {"-B", "-C", "--force-create"} and is_shared(rest[index + 1], shared):
                    return f"it resets the shared branch '{rest[index + 1]}' to another commit"
    return None


def runs_tug(command: str, *words: str, unless_flags: tuple[str, ...] = (), required_flag: str | None = None) -> bool:
    """True for a shell command that runs `tug` with these first words, such as ("records", "publish")."""
    if words[-1] not in command:
        return False
    for segment in _segments(_tokens(command)):
        found = _command_words(segment)
        if found and os.path.basename(found[0]) == "tug" and _operands(found)[: len(words)] == list(words):
            if required_flag is not None and not any(word.partition("=")[0] == required_flag for word in found[1:]):
                continue
            if not any(flag in found[1:] for flag in unless_flags):
                return True
    return False


def removes_tugboat(command: str) -> bool:
    """True for a shell command that runs `tug remove`, which takes these very checks out of the repo."""
    return runs_tug(command, "remove")


# ------------------------------------------------------------ the decision


def _protected(compiled: permissions.Compiled, path: str, removal: bool = False) -> permissions.Protected | None:
    """The entry that protects a path. A removal also counts when the path is a folder that holds a protected one."""
    probe = path.replace("*", "x").replace("?", "x") if any(sign in path for sign in "*?") else path
    found = permissions.match(compiled, probe) if probe else None
    if found is None and removal:
        for entry in compiled.protected:
            first = entry.pattern.split("/")[0]
            if "*" not in first and "?" not in first and globmatch.reaches(entry.pattern, probe or first):
                return entry
    return found


def _path_decision(surface: str, path: str, entry: permissions.Protected) -> Decision:
    where = "the team repo's list" if entry.source == permissions.TEAM else "Tugboat's own files"
    what = f"Tugboat: `{path}` is a protected path (pattern `{entry.pattern}`, from {where}). {entry.reason}"
    if surface == CLAUDE:
        return Decision(ASK, f"{what} The developer decides whether the agent may change it.")
    return Decision(DENY, f"{what} An agent may not change it here. Tell the developer, who can make the change themselves.")


def _home_decision(surface: str, given: str) -> Decision:
    what = (
        f"Tugboat: `{given}` is inside Tugboat's own folder on this machine ({paths.tug_home()}). "
        "It holds the team repo and the task records. Only the `tug` command writes there, and a record is never edited."
    )
    if surface == CLAUDE:
        return Decision(ASK, f"{what} The developer decides whether the agent may change it.")
    return Decision(DENY, f"{what} An agent may not change it. Tell the developer, who can make the change themselves.")


def _secret_decision(findings: list[secretscan.Finding], where: str) -> Decision:
    return Decision(
        DENY,
        f"Tugboat: {where} holds what looks like a secret ({secretscan.describe(findings)}). "
        "A secret does not go into a file, a commit, or a command. Use a placeholder, or read the value from the keychain or the environment at run time. "
        "If this is not a secret, tell the developer, who can make the change themselves.",
    )


def decide(
    payload: dict[str, Any],
    repo: Path,
    compiled: permissions.Compiled,
    current_branch: Callable[[str], str | None],
    shared: tuple[str, ...] = (),
) -> Decision:
    """Allow, ask, or deny one tool call."""
    kind = kind_of(payload.get("tool_name"))
    if kind is None:
        return Decision(ALLOW)
    surface = surface_of(payload)
    cwd = payload.get("cwd")
    cwd = cwd if isinstance(cwd, str) and os.path.isabs(cwd) else os.fspath(repo)
    tool_input = payload.get("tool_input")

    if kind == "tracker":
        tool = payload.get("tool_name")
        return _tracker_decision(surface, tracker_action(tool) or TRACKER_UNKNOWN, str(tool), tool_input)

    if kind == "write":
        written, texts = write_parts(tool_input)
        for text in texts:
            findings = secretscan.find(text)
            if findings:
                return _secret_decision(findings, "the text to be written")
        for given in written:
            path = repo_relative(repo, cwd, given)
            if path is None and in_tug_home(cwd, given):
                return _home_decision(surface, given)
            entry = _protected(compiled, path) if path else None
            if entry is not None:
                return _path_decision(surface, path or given, entry)
        return Decision(ALLOW)

    command = tool_input.get("command") if isinstance(tool_input, dict) else tool_input
    if not isinstance(command, str) or not command.strip():
        return Decision(ALLOW)
    findings = secretscan.find(command)
    if findings:
        return _secret_decision(findings, "the shell command")
    problem = git_problem(command, cwd, shared, current_branch)
    if problem:
        return Decision(DENY, f"Tugboat: this git command is not allowed, because {problem}. A shared branch is changed through a pull request. If the developer wants this, they run it themselves.")
    from tugboat.confirmation import ACTIONS
    if any(runs_tug(command, "question", action) for action in ACTIONS):
        return Decision(DENY, "Tugboat: a person must review and sign this decision in a terminal. Agents can run tug question review.")
    if runs_tug(command, "notes", required_flag="--propose-conflict"):
        return Decision(DENY, "Tugboat: a developer reviews and sends a note conflict from Terminal. Agents can save a local report.")
    if runs_tug(command, "bootstrap", unless_flags=("--help", "-h")):
        return Decision(DENY, "Tugboat: a maintainer runs bootstrap in Terminal. Drafts are private.")
    if runs_tug(command, "setup", unless_flags=("--check", "--help", "-h")):
        return Decision(DENY, "Tugboat: a developer runs tug setup in a terminal. Agents can run tug setup --check.")
    if any(runs_tug(command, "update", required_flag=flag) for flag in ("--auto", "--no-auto")):
        return Decision(DENY, "Tugboat: a developer changes automatic updates in Terminal. Agents can run tug update --auto-status.")
    if runs_tug(command, "init", unless_flags=("--yes", "--check", "--help", "-h")):
        return Decision(DENY, "Tugboat: interactive tug init offers hook setup. A person runs it in a terminal.")
    if runs_tug(command, "codex", "remove") or runs_tug(command, "codex", "install"):
        return Decision(DENY, "Tugboat: only a developer can change Codex hooks in a terminal.")
    if removes_tugboat(command):
        what = "Tugboat: `tug remove` takes Tugboat's checks out of this repo."
        if surface == CLAUDE:
            return Decision(ASK, f"{what} The developer decides whether the agent may run it.")
        return Decision(DENY, f"{what} An agent may not run it here. Tell the developer, who can run it themselves in a terminal.")
    tracker = shell_tracker_action(command)
    if tracker == COMMENT:
        return _comment_decision(surface, "", "")
    if tracker == TRACKER_WRITE:
        return Decision(DENY, f"Tugboat: this command changes the tracker. {_TRACKER_DENIED}")
    if runs_tug(command, "expire"):
        return Decision(DENY, "Tugboat: `tug expire` removes task records from the team repo for the whole team. A teammate runs it in a terminal and confirms. Tell the developer that it is due.")
    if runs_tug(command, "records", "history"):
        return Decision(DENY, "Tugboat: published historical records are for direct review in Terminal. Use tug status for active task context.")
    if runs_tug(command, "task", "remove", unless_flags=("--check", "--help", "-h")):
        return Decision(DENY, "Tugboat: `tug task remove` deletes a task's records, for the whole team when they are published. A person reviews and confirms it in a terminal. Run `tug task remove --check 'KEY'` to show the review, and tell the developer. KEY is `SHOP-123`, `owner/repo#123`, or the issue number alone in a GitHub app repo.")
    if runs_tug(command, "records", "discard"):
        return Decision(DENY, "Tugboat: `tug records discard` deletes a task record. Only the developer runs it, in a terminal. Tell them which record and why.")
    if runs_tug(command, "visual", "publish"):
        return Decision(DENY, "Tugboat: review and confirm the visual record snapshot in your terminal.")
    if runs_tug(command, "records", "publish"):
        what = "Tugboat: `tug records publish` sends this machine's task records to the team repo, where the whole team reads them."
        if surface == CLAUDE:
            return Decision(ASK, f"{what} The developer confirms it.")
        return Decision(DENY, f"{what} The developer confirms it by running it in a terminal. Tell them.")
    for given, removal in shell_writes(command):
        path = repo_relative(repo, cwd, given)
        if path is None:
            if in_tug_home(cwd, given):
                return _home_decision(surface, given)
            continue
        entry = _protected(compiled, path, removal)
        if entry is not None:
            return _path_decision(surface, path or given, entry)
    return Decision(ALLOW)
