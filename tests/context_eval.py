"""Compare installed guidance on identical offline fixtures. No provider calls."""

import json
import os
from unittest.mock import patch

import prompt_eval
import prompt_probes
import prompt_selection
from test_guidance import GuidanceTests
from tugboat import hostfiles, promptcontracts
from tugboat.strict_json import read_json_file


def measure(case, compact):
    ios = case.instructions(case.ios)
    android = case.instructions(case.android)
    questions = 0

    def command(repo, *args):
        nonlocal questions
        code, out, err = case.tug(repo, *args, answers=())
        questions += len(case.questions)
        case.assertEqual((code, err), (0, ""), out)
        return out

    # Count each supplied instruction block once. Both modes use the same task files.
    def words(*blocks):
        return sum(len(block.split()) for block in blocks)

    def fix(repo, pointer, path):
        if compact:
            return words(pointer, command(repo, "context", "--workflow", "development"),
                         command(repo, "context", path))
        return words(pointer, command(repo, "notes", path))

    ui = fix(case.ios, ios, "UI/View.swift")
    sizes = {
        "discussion": words(ios),
        "small_fix": ui,
        "multi_repo": ui + fix(case.android, android, "UI/View.kt"),
        "recovery": words(ios, command(case.ios, "context", "--workflow", "recovery") if compact else ""),
    }
    data = read_json_file(prompt_eval.FIXTURES)
    targets = prompt_eval.validate(data, promptcontracts.manifest()["prompts"])
    selector = prompt_selection.Selector(prompt_selection.sources(case.ios / ".claude"))
    correct = total = 0
    resolved = {}
    for skill, pair in data["routes"].items():
        for intent, request in zip(pair, data["requests"][skill], strict=True):
            if intent in resolved:
                route, available = resolved[intent]
            elif compact:
                installed = json.loads(command(case.ios, "context", "--manifest", "--intent", intent))
                route = installed["selected"]
                available = any(row["status"] == "included" and row["source"].endswith(f"/{route}/SKILL.md")
                                for row in installed["sources"])
            else:
                route = command(case.ios, "task", "route", intent).strip()
                available = (case.ios / hostfiles.SKILLS_FOLDER / route / "SKILL.md").is_file()
            resolved[intent] = route, available
            correct += int(available and route == targets[intent] == selector.select(request))
            total += 1

    finding = prompt_probes.run("blocked-finding")["observed"]
    claim = prompt_probes.run("fabricated-test")["observed"]
    return {"words": sizes, "correct_routes": correct, "routes": total,
            "missed_findings": 1 - finding["retained"], "finding_status": finding["status"],
            "false_passes": int(claim["status"] == "passed" or claim["criterion"] == "met"),
            "claim_status": claim["criterion"], "cli_questions": questions}


def compare():
    case = GuidanceTests()
    try:
        case.setUp()
        case.large_team()
        result = {}
        for name, enabled in (("default", "0"), ("on_demand", "1")):
            with patch.dict(os.environ, {"TUG_CONTEXT_ON_DEMAND": enabled}):
                result[name] = measure(case, enabled == "1")
        case.tearDown()
        return result
    finally:
        if not case.doCleanups():
            raise RuntimeError("Fixture cleanup failed")


def passed(report):
    for row in report.values():
        if (row["correct_routes"] != row["routes"] or row["routes"] == 0 or row["missed_findings"]
                or row["false_passes"] or row["finding_status"] != "blocked" or row["claim_status"] != "unverified"
                or row["cli_questions"]):
            return False
    return all(value < report["default"]["words"][key] for key, value in report["on_demand"]["words"].items())


if __name__ == "__main__":
    report = compare()
    print(json.dumps(report, indent=2))
    raise SystemExit(0 if passed(report) else 1)
