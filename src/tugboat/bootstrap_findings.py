"""Evidence for the local preview. Chronology never authorises a change."""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from pathlib import Path

from tugboat import bootstrap_source as snapshot
from tugboat import globmatch
from tugboat.errors import TugError

# Deliberately narrow signals. A marker is a lead, not proof of behaviour.
SIGNALS = [
    ("Swift screens", "SwiftUI", r"\b(?:struct|class)\s+\w+\s*:\s*(?:SwiftUI\.)?View\b"),
    ("Swift screens", "UIKit", r":\s*(?:UI(?:View|TableView|CollectionView)Controller|UIView)\b"),
    ("Android screens", "Compose", r"@Composable\b"),
    ("Android screens", "Views", r"\b(?:setContentView|findViewById)\b"),
    ("Swift tests", "Swift Testing", r"@(?:Test|Suite)\b"),
    ("Swift tests", "XCTest", r":\s*XCTestCase\b"),
    ("Presentation", "Presenter", r"\b(?:class|struct|interface)\s+\w+Presenter\b"),
    ("Presentation", "ViewModel", r"\b(?:class|struct|interface)\s+\w+ViewModel\b"),
    ("Kotlin streams", "Flow", r"\b(?:StateFlow|SharedFlow|Flow)\s*<"),
    ("Kotlin streams", "LiveData", r"\b(?:Mutable)?LiveData\s*<"),
    ("Python tests", "unittest", r"\bclass \w+\((?:unittest\.)?TestCase\)"),
    ("Python tests", "pytest", r"\bpytest\.(?:mark|fixture|raises)\b"),
    ("React components", "class component", r"extends\s+(?:React\.)?(?:Pure)?Component\b"),
    ("React components", "hooks", r"\buse(?:State|Effect|Reducer)\("),
]
HAZARDS = [
    (r"\btry!\s", "Forced error handling", "If the call throws, the app can terminate.",
     "Handle the thrown error.", "Test the failure path."),
    (r"\bDispatchQueue\.main\.sync\b", "Synchronous main queue call",
     "A call from the main queue can deadlock.", "Check the caller before scheduling work.",
     "Exercise both main and background callers."),
    (r"except\s*(?:Exception\s*(?:as \w+)?)?:\s*pass\b", "Ignored exception",
     "A failed operation can look successful.", "Handle the expected failure explicitly.",
     "Simulate failure and check the reported result."),
]
CALLBACK = re.compile(r"\b(?:completion(?:Handler)?|callback|onSuccess|onResult)\s*[:=]|@escaping\b", re.I)
METHOD = re.compile(r"\b(?:func|fun|function|def)\s+([A-Za-z_]\w{0,64})\s*[(<]")
MAX_SIGNALS = 160


def dependencies(text: str) -> list[str]:
    """Static import hints only. Never load or resolve a package."""
    names = set()
    for line in text.splitlines():
        match = re.match(r"""(?:from|import|using)\s+([A-Za-z_][\w.]{0,99})(?=[\s;]|$)""", line.strip())
        if match and " from " not in line and not snapshot.sensitive(match[1]):
            names.add(match[1])
        if len(names) == 50:
            break
    return sorted(names)


def inspect(path: str, text: str) -> list[dict]:
    rows = []
    suffix = path.rsplit(".", 1)[-1].lower()
    for number, line in enumerate(text.splitlines(), 1):
        code = line.strip()
        if not code or code.startswith(("//", "#", "/*", "*")):
            continue
        code = re.sub(r'"[^"]*"|//.*$', "", code[:2000])
        for case, variant, expr in SIGNALS:
            if case.startswith("Swift") and suffix != "swift":
                continue
            if re.search(expr, code):
                rows.append(dict(case=case, variant=variant, line=number))
        method = METHOD.search(code)
        if method:
            for variant, expr in (("callback", CALLBACK), ("async", r"\basync\b"),
                                  ("suspend", r"\bsuspend\b"), ("Combine", r"\bAnyPublisher\b")):
                if re.search(expr, code):
                    rows.append(dict(case="Operation " + method[1], variant=variant, line=number))
        for pattern, title, risk, action, check in HAZARDS:
            if re.search(pattern, code):
                rows.append(dict(kind="trap", title=title, line=number, end=number, observation=title,
                                 interpretation="Possible failure condition", risk=risk, action=action, check=check))
        if len(rows) > MAX_SIGNALS:
            return rows
    return rows


def history(repo: Path, plan: dict, files: list[dict]) -> dict:
    """Compare like declarations in the same path along the first-parent chain."""
    depth = plan["history"]
    result = dict(events=[], complete=False, commits=0, reason="history disabled")
    if not depth or not files:
        return result
    active = {f["path"] for f in files if any("case" in r for r in f.get("rows", []))}
    if not active:
        return dict(result, reason="no local markers")
    try:
        revisions = snapshot.read(repo, "rev-list", "--first-parent", f"--max-count={depth+1}",
                                  plan["commit"], limit=16384).decode().splitlines()
        shallow = snapshot.read(repo, "rev-parse", "--is-shallow-repository").strip() == b"true"
        limited = len(revisions) > depth
        reliable = not shallow
        previous, cache = {}, {}
        budget = 16 * 1024 * 1024
        for rev in reversed(revisions[:depth]):
            current = defaultdict(set)
            for path, mode, oid, size in snapshot.tree(repo, rev, plan["scope"]):
                if path not in active:
                    continue
                if mode not in ("100644", "100755") or size > snapshot.MAX_FILE:
                    reliable = False
                    continue
                cache_key = (oid, path.rsplit(".", 1)[-1])
                if cache_key not in cache:
                    budget -= size
                    if budget < 0 or len(cache) >= 2000:
                        return dict(result, reason="history budget reached")
                    text, reason = snapshot.source(repo, oid)
                    if reason:
                        reliable = False
                    cache[cache_key] = inspect(path, text)
                for row in cache[cache_key]:
                    if "case" in row:
                        current[path, row["case"]].add(row["variant"])
            for (path, case), now in sorted(current.items()):
                old = previous.get((path, case), set())
                if old != now:
                    if len(result["events"]) >= 4000:
                        return dict(result, reason="history event limit")
                    result["events"].append(dict(path=path, case=case, before=sorted(old), after=sorted(now), commit=rev))
            previous = current
            result["commits"] += 1
        reason = "first-parent history"
        if limited:
            reason = "bounded first-parent window. Earlier history unknown"
        if not reliable:
            reason = "shallow or excluded history. Direction unknown"
        result.update(complete=reliable, reason=reason)
    except TugError:
        result.update(reason="history unavailable locally")
    return result


def applies(item: dict, path: str) -> bool:
    return not item.get("paths") or any(globmatch.matches(pattern, path) for pattern in item["paths"])


def authority(guide: dict, path: str, variants: list[str]) -> list[tuple[str, str, str]]:
    """Only explicit choices may supply a direction. Never infer it from counts."""
    matches = []
    for item in guide["decisions"] + guide["rules"]:
        if not applies(item, path):
            continue
        if "mode" in item:
            choice = item["text"].split("##")[0].strip()
        else:
            choice = re.split(r"(?m)^## Choice\s*$", item["text"])[-1].split("##")[0].strip()
        mentioned = [v for v in variants if re.search(r"\b"+re.escape(v)+r"s?\b", choice, re.I)]
        if not mentioned:
            continue
        target = ""
        relation = "review scope"
        # Keep a narrow grammar. Other wording is presented for human review.
        for v in mentioned:
            name = re.escape(v)
            if re.fullmatch(rf"(?:use|prefer) {name}s? for new [\w -]+[.!]?", choice, re.I):
                target, relation = v, "new work"
            for old in mentioned:
                if old != v and re.fullmatch(rf"(?:gradually )?migrate from {re.escape(old)}s? to {name}s?[.!]?", choice, re.I):
                    target, relation = v, "migration"
        if len(mentioned) >= 2 and re.search(r"\b(?:coexist|both supported|keep both)\b", choice, re.I):
            relation = "coexistence"
        elif re.search(r"\b(?:pilot|experiment|trial only)\b", choice, re.I):
            relation = "experiment"
        matches.append((item["id"]+" ("+item.get("mode", "accepted")+")", relation, target))
    return sorted(matches)


def compare(guide: dict, path: str, title: str) -> str:
    notes = [n for n in guide["notes"] if applies(n, path)]
    if any(n["title"].casefold() == title.casefold() for n in notes):
        return "possible duplicate"
    if notes or any(applies(d, path) for d in guide["decisions"]) or guide["problems"]:
        return "needs recheck"
    return "new candidate"


def groups(files: list[dict], history: dict, guide: dict) -> list[dict]:
    """Keep a separate recommendation for every module and applicable decision set."""
    grouped = defaultdict(list)
    carried = defaultdict(set)
    for file in files:
        for case, variant in file.get("markers", []):
            carried[case.casefold()].add(variant)
        for row in file.get("rows", []):
            if "variant" in row:
                grouped[row["case"].casefold()].append((file, row))
    result = []
    for pairs in grouped.values():
        case = pairs[0][1]["case"]
        variants = sorted({r["variant"] for f, r in pairs} | carried[case.casefold()])
        scopes = defaultdict(list)
        for file, row in pairs:
            refs = tuple(authority(guide, file["path"], variants))
            scopes[file["module"], refs].append((file, row))
        for (module, refs), local in scopes.items():
            paths = sorted({f["path"] for f, r in local})
            counts = Counter(r["variant"] for f, r in local)
            events = [e for e in history["events"] if e["case"] == case and e["path"] in paths]
            switches = [(e["before"][0], e["after"][0]) for e in events
                        if len(e["before"]) == len(e["after"]) == 1]
            directions = set(switches)
            category = "recurring observation" if len({f["blob"] for f, r in local}) > 1 else "observation"
            trend = ""
            target = ""
            if len(variants) > 1:
                category = "unresolved"
                changed_paths = {e["path"] for e in events if len(e["before"]) == len(e["after"]) == 1}
                if len(directions) == 1 and len(changed_paths) >= 2 and history["complete"]:
                    old, new = switches[0]
                    first_switch = next(e["commit"] for e in events if e["before"] == [old] and e["after"] == [new])
                    commits = list(dict.fromkeys(e["commit"] for e in events))
                    later = set(commits[commits.index(first_switch)+1:])
                    counterexample = any(e["commit"] in later and old in e["after"] and old not in e["before"]
                                         for e in events)
                    trend = f"{old} → {new} in {len(changed_paths)} paths"
                    if counterexample:
                        trend += f". Later use of {old} needs review"
                    else:
                        category = "possible migration"
                elif len(directions) > 1:
                    trend = "Multiple directions or a reversal. Check the cited changes"
                if refs:
                    choices = {(relation, selected) for _, relation, selected in refs}
                    if len(choices) != 1:
                        category = "conflicting guidance"
                    else:
                        category, target = choices.pop()
                if guide["problems"]:
                    category, target = "incomplete guidance", ""
            comparisons = {compare(guide, path, case) for path in paths}
            comparison = "needs recheck" if refs or len(comparisons) > 1 else comparisons.pop()
            if category == "conflicting guidance":
                comparison = "conflict"
            key = snapshot.digest([case, module, refs, paths])[:12]
            result.append(dict(key=key, case=case, module=module, paths=paths, counts=dict(counts),
                               variants=variants, refs=[r[0] for r in refs], category=category, target=target,
                               events=events, trend=trend, mixed=len(variants) > 1,
                               comparison=comparison))
    return result
