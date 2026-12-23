"""One assessment of Bootstrap findings, as data and as an offline page.

The page holds the same data that the CLI prints. It reads nothing from the
network and writes nothing into the application. What a reviewer picks there
is a proposed edit: only `tug bootstrap apply-review` can save it.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import tempfile
from collections import Counter
from pathlib import Path

from tugboat import bootstrap_classify as classify
from tugboat import bootstrap_source as source
from tugboat import finding_routes as routes
from tugboat import apprepo, configexplain, layersync, paths, reportpage as page, secretscan
from tugboat.errors import EXIT_OK, DataError, TugError
from tugboat.strict_json import pretty_json

SCHEMA = "tug.assessment/1"
CHOICES_SCHEMA = "tug.review-choices/1"
MARKER = "<!doctype html>\n<!-- tugboat assessment report -->\n"
ASSETS = Path(__file__).parent / "report_assets"

# Every finding is in exactly one group. "undecided" counts the open ones among the last two.
GROUPS = ("covered", "duplicate", "blocked", "proposed")
COUNTS = ("discovered", *GROUPS, "undecided")
DECIDED = ("accept", "decline", "defer")
# A browser can edit proposed text for these types only. Commands, values and tools stay in the findings file.
EDITABLE = ("knowledge", "decision", "rule", "skill", "agent")


def group(result: routes.Recommendation) -> str:
    if result.status == routes.DUPLICATE:
        return "duplicate"
    if result.status == routes.BLOCKED:
        return "blocked"
    return "covered" if result.action == routes.REUSE else "proposed"


def is_scanned(finding: routes.Finding) -> bool:
    return finding.resource is not None


def editable(result: routes.Recommendation) -> bool:
    return not is_scanned(result.finding) and result.status != routes.POLICY and result.kind in EDITABLE


def _shown(text: str) -> str:
    """Existing guidance beside a proposal. Hide anything that reads as a secret or a contact."""
    return "[redacted]" if text and (source.sensitive(text) or secretscan.find(text)) else text


def _texts(kind: str, result: routes.Recommendation) -> tuple[str, str]:
    """The current and the proposed value of one change."""
    finding, closest = result.finding, result.closest
    if kind == "command":
        return (" ".join(closest.command) if closest else ""), " ".join(finding.command)
    if kind == "requirement":
        word = {True: "enabled", False: "disabled", None: ""}
        return (word[closest.enabled] if closest else ""), word[finding.enabled]
    return (_shown(closest.body) if closest else ""), finding.content


def _permissions(result: routes.Recommendation) -> list[str]:
    finding, closest = result.finding, result.closest
    if result.status == routes.POLICY:
        return [f"Changes {result.destination} through its own review. This report cannot approve it."]
    if result.kind != "agent" or not finding.tools:
        return []
    found = [f"Asks for the tools {', '.join(sorted(finding.tools))}."]
    # A new agent starts from the read-only tools. An existing one starts from its own.
    if extra := sorted(set(finding.tools) - set(closest.tools if closest else routes.READ_ONLY_TOOLS)):
        found.append(f"Adds {', '.join(extra)}. Tool access needs a separate permissions review.")
    return found


def _resource_id(result: routes.Recommendation) -> str | None:
    finding = result.finding
    if finding.target and finding.target.startswith(result.kind + ":"):
        return finding.target
    if result.closest and result.action == routes.UPDATE:
        return result.closest.key
    return f"knowledge:{finding.resource}" if result.kind == "knowledge" and finding.resource else None


def _lock(result: routes.Recommendation, locked: dict | None) -> str:
    """What accepting would mean for this application's lock. `tug layer project` shows the exact difference."""
    if locked is None:
        return "This application has no layered lock."
    if result.status == routes.POLICY:
        return "This report changes no lock."
    if result.action == routes.REUSE:
        return f"No change. {result.closest.key} is already in effect."
    if result.layer != routes.PROJECT:
        return (f"No change until the {result.layer.capitalize()} layer publishes it "
                "and this application locks that revision.")
    name = _resource_id(result)
    if not name:
        return "It needs a target ID before it can enter the lock."
    return f"Would {'change' if name in locked else 'add'} {name} in {apprepo.LOCK}."


def _dependencies(result: routes.Recommendation, results: list, context: routes.Context) -> list[dict]:
    approved = {r.key for r in context.resources if r.state == routes.INHERITED}
    rows = []
    for name in result.finding.references:
        providers = [r for r in results if name in (r.finding.key, r.finding.target) and r.finding.key != result.finding.key]
        if name in approved:
            state = "approved"
        elif not providers:
            state = "missing"
        else:
            state = "blocked" if any(r.status == routes.BLOCKED for r in providers) else "proposed"
        rows.append(dict(name=name, state=state, findings=[r.finding.key for r in providers]))
    return rows


def _item(result: routes.Recommendation, state: str, saved: dict, inputs: str,
          results: list, context: routes.Context, locked: dict | None) -> dict:
    finding = result.finding
    current, proposed = _texts(result.kind, result)
    previous = saved.get(classify._identity(finding), {}) if state != "changed" else {}

    def resource(item):
        return dict(id=item.key, layer=item.layer, state=item.state, source=item.source)

    return dict(
        key=finding.key, title=finding.title, shared_title=configexplain.safe_text(finding.title),
        observation=finding.observation, origin="scan" if is_scanned(finding) else "file",
        status=result.status, group=group(result), type=result.kind, alternatives=list(result.alternatives),
        layer=result.layer, action=result.action, owner=result.owner, reviewer=result.reviewer,
        destination=result.destination, inheritance=result.inheritance, adoption=result.adoption,
        enforcement=result.enforcement, repositories=list(finding.apps), platform=finding.platform,
        paths=list(finding.paths),
        evidence=[dict(kind=e.kind, path=e.path, revision=e.revision[:12], lines=e.lines, verified=e.verified)
                  for e in finding.evidence],
        contrary=list(finding.contrary), reasons=list(result.reasons), questions=list(result.questions),
        conflicts=[dict(sources=[c.first, c.second], reason=c.reason) for c in result.conflicts],
        blocked_by=list(result.blocked_by), dependencies=_dependencies(result, results, context),
        closest=resource(result.closest) if result.closest else None, leads=[resource(r) for r in result.leads],
        current=current, proposed=proposed, editable=editable(result), permissions=_permissions(result),
        lock=_lock(result, locked), inputs=inputs, choice=state,
        correction=dict(previous.get("correction", {})), rationale=previous.get("rationale") or "")


def counts(items: list[dict]) -> dict[str, list[str]]:
    """Finding IDs behind each count."""
    found = {name: [] for name in COUNTS}
    for item in items:
        found["discovered"].append(item["key"])
        found[item["group"]].append(item["key"])
        if item["group"] in ("blocked", "proposed") and item["choice"] not in DECIDED:
            found["undecided"].append(item["key"])
    return found


def _coverage(scan: classify.Scan | None, items: list[dict], supplied: bool) -> dict:
    notes, state = [], "complete"
    if scan:
        plan, run, files = scan
        excluded = Counter(run["skipped"])
        excluded.update(f["reason"] for f in files if f["reason"] and not f.get("carried"))
        carried = sum(bool(f.get("carried")) for f in files)
        notes.append(f"Scan {run['id']} read {sum(not f['reason'] for f in files)} files "
                     f"in {plan['scope'] or 'the whole app'} at {plan['commit'][:12]}.")
        if excluded:
            reasons = ", ".join(f"{name} {number}" for name, number in sorted(excluded.items()))
            notes.append(f"Excluded files: {sum(excluded.values())} ({reasons}).")
        if carried:
            notes.append(f"Unchanged files carried forward without current findings: {carried}.")
        if skipped := sum(bool(f.get("model_skipped")) for f in files):
            notes.append(f"Files outside the local model's limits: {skipped}.")
        if plan["scope"] or excluded or carried or skipped:
            state = "partial"
    if supplied:
        notes.append("Some findings were supplied in a file. Areas that they do not cite are unknown.")
        state = "partial"
    if unverified := sum(not item["evidence"] or not all(e["verified"] for e in item["evidence"]) for item in items):
        notes.append(f"Findings with evidence that does not match the cited or current commit: {unverified}.")
        state = "partial"
    return dict(state=state, notes=notes)


def _scrub(value, places: list[tuple[str, str]]):
    """Remove hidden characters and the folders of this machine from everything that goes on the page."""
    if isinstance(value, str):
        text = page._UNSEEN.sub("", value.replace("\r\n", "\n"))
        for found, shown in places:
            text = text.replace(found, shown)
        return text
    if isinstance(value, dict):
        return {key: _scrub(item, places) for key, item in value.items()}
    if isinstance(value, list):
        return [_scrub(item, places) for item in value]
    return value


def machine_places(repo: Path) -> list[tuple[str, str]]:
    """The folders of this machine and the placeholders that replace them, longest first."""
    return sorted({(str(folder), shown) for folder, shown in (
        (repo.resolve(), "<checkout>"), (repo.absolute(), "<checkout>"),
        (paths.tug_home().resolve(), "<tugboat home>"), (paths.tug_home().absolute(), "<tugboat home>"),
        (Path.home(), "~")) if len(str(folder)) > 1}, key=lambda place: -len(place[0]))


def build(repo: Path, gathered: classify.Gathered, saved: dict, *, supplied: bool) -> dict:
    """The `tug.assessment/1` data. The same inputs always give the same ID."""
    context, problems, findings, proposals, scan = gathered
    results, states = classify.judge(findings, context, saved, proposals)
    lock, locked = None, None
    if not context.traditional and apprepo.has_layered_config(repo):
        result, _ = layersync.active(repo)
        locked = result.document["resolved"]
        lock = hashlib.sha256(json.dumps(result.document, sort_keys=True).encode()).hexdigest()[:12]
    items = []
    for result in results:
        finding = result.finding
        fresh = routes.recommend(finding, classify.own_context(context, proposals, finding.key))
        items.append(_item(result, states[finding.key], saved, routes.inputs(fresh), results, context, locked))
    data = dict(
        schema=SCHEMA, app=context.app, platform=context.platform, revision=source.revision(repo, "HEAD"),
        run=scan.run["id"] if scan else None, layers=sorted(context.connected, key=routes.RANK.get), lock=lock,
        coverage=_coverage(scan, items, supplied), problems=problems, counts=counts(items), items=items)
    data = _scrub(data, machine_places(repo))
    return dict(data, id=routes.digest(data))


# -------------------------------------------------------------------- the page


def _asset(name: str) -> str:
    try:
        return (ASSETS / name).read_text(encoding="utf-8")
    except (OSError, UnicodeError) as error:
        raise TugError("Cannot read the report assets. Reinstall Tugboat.") from error


def _hash(text: str) -> str:
    return "'sha256-" + base64.b64encode(hashlib.sha256(text.encode()).digest()).decode() + "'"


def _embed(data: dict) -> str:
    """JSON that no text inside it can use to close its element."""
    return (json.dumps(data, ensure_ascii=True, sort_keys=True)
            .replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026"))


def _text_alternative(data: dict) -> str:
    """The whole assessment without script."""
    blocks: list[page.Block] = [page.Heading(2, "Text version"), page.Text(
        "Script is off, so this page cannot record choices. Use tug bootstrap classify in Terminal.")]
    blocks.append(page.Table(("Count", "Findings", "IDs"), tuple(
        (name, str(len(keys)), ", ".join(keys)) for name, keys in data["counts"].items())))
    for item in data["items"]:
        cited = "; ".join(f"{e['kind']} {e['path']} {e['lines']}".strip() + ("" if e["verified"] else " (not verified)")
                          for e in item["evidence"])
        blocks.append(page.Heading(3, f"{item['key']} · {item['title']}"))
        blocks.append(page.Facts(tuple((name, value or "none") for name, value in (
            ("Status", item["status"]), ("Observed", item["observation"]), ("Recommendation",
             f"{item['action']} · {item['type']} in {item['layer']}"), ("Owner", item["owner"]),
            ("Destination", item["destination"]), ("Evidence", cited), ("Contrary", "; ".join(item["contrary"])),
            ("Open questions", " ".join(item["questions"])),
            ("Conflicts", "; ".join(c["reason"] for c in item["conflicts"])), ("Current", item["current"]),
            ("Proposed", item["proposed"]), ("Your choice", item["choice"])))))
    return page.html_blocks(blocks)


def render(data: dict) -> str:
    """One HTML file. Its policy allows only the script and style that it carries."""
    style, script = _asset("assessment.css"), _asset("assessment.js")
    policy = (f"default-src 'none'; script-src {_hash(script)}; style-src {_hash(style)}; "
              "base-uri 'none'; form-action 'none'")
    return (
        MARKER + '<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        f'<meta http-equiv="Content-Security-Policy" content="{policy}">\n'
        '<meta name="referrer" content="no-referrer">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>Bootstrap assessment · {page.html_text(data['app'])}</title>\n<style>{style}</style>\n</head>\n<body>\n"
        '<a class="skip" href="#findings">Skip to findings</a>\n'
        "<header><h1>Bootstrap assessment</h1></header>\n<main id=\"app\"></main>\n"
        f"<noscript>\n{_text_alternative(data)}\n</noscript>\n"
        f'<script type="application/json" id="assessment">{_embed(data)}</script>\n'
        f"<script>{script}</script>\n</body>\n</html>\n"
    )


def write(repo: Path, target: Path, html: str, *, marker: str = MARKER) -> Path:
    """Write the page for this account only. Replace nothing but an earlier report."""
    target = target.expanduser().absolute()
    if target.is_symlink():
        raise DataError("The report path cannot be a symbolic link.")
    target = target.parent.resolve() / target.name
    if target.is_relative_to(repo.resolve()):
        raise DataError("Keep the report outside the application checkout.")
    temporary = None
    try:
        if target.exists():
            with target.open("rb") as handle:
                if handle.read(len(marker)) != marker.encode():
                    raise DataError(f"{target.name} is not an earlier report. Choose another file.")
        descriptor, temporary = tempfile.mkstemp(dir=target.parent, prefix=".report-")
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(html)
        os.replace(temporary, target)
    except (OSError, UnicodeError) as error:
        raise TugError(f"Cannot write the report. Check the folder and its permissions. {error}") from error
    finally:
        if temporary:
            Path(temporary).unlink(missing_ok=True)
    return target


def run(repo: Path, args: argparse.Namespace) -> int:
    gathered = classify.gather(repo, args)
    saved = classify._saved(classify.choices_folder(repo, create=False))
    data = build(repo, gathered, saved, supplied=bool(args.findings))
    if args.json:
        print(pretty_json(data))
        return EXIT_OK
    html = render(data)
    target = args.output or classify.choices_folder(repo, create=True) / "assessment.html"
    target = write(repo, target, html)
    print(f"Assessment of {data['app']} · {data['coverage']['state']} coverage")
    for note in (*data["coverage"]["notes"], *data["problems"]):
        print(f"  {note}")
    for name, keys in data["counts"].items():
        shown = ", ".join(keys[:classify.MAX_SHOWN]) + (f" and {len(keys) - classify.MAX_SHOWN} more" if len(keys) > classify.MAX_SHOWN else "")
        print(f"  {name} {len(keys)}" + (f" · {shown}" if keys else ""))
    print(f"Open this file in a browser: {target}")
    print("Export your choices there, then run tug bootstrap apply-review with the same run and findings file.")
    print("No guidance, repository or permission changed.")
    return EXIT_OK
