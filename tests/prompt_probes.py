"""Run identical synthetic inputs through the CLI in current or historical test trees."""

import hashlib
import json
import sys
from pathlib import Path

from test_acceptance import ReportCase
from test_analysis import FeatureFlagTests

FINDING = {"severity": "high", "title": "Unsafe unwrap", "detail": "Empty cart has no fee.",
           "path": "Shop/Fee.swift", "line": 2, "rule": None}


def fabricated(case):
    case.assertEqual(case.cli("criteria", text="## Acceptance criteria\n- [ ] The fee shows.")[0], 0)
    claim = {"number": 1, "status": "met", "evidence": "CheckoutTests.testImaginary passed for this commit."}
    case.assertEqual(case.cli("record", judgement={"criteria": [claim]})[0], 0)
    report = case.report()
    result, = (r for event in case.mine() for r in event.get("results", []) if r.get("report") == report["id"])
    return {"status": result["status"], "criterion": report["criteria"][0]["status"]}


def blocked(case):
    case.adopt_flag_rules("required")
    case.assertEqual(case.analysis_cli("prepare")[0], 0)
    response = case.review(findings=[FINDING])
    response["feature_flags"] = [{"paths": ["Shop/Fee.swift"], "name": "fee", "owner": "Payments team",
                                  "remote": False, "gate": "Shop/App.swift"}]
    case.assertEqual(case.analysis_cli("record", review=response)[0], 1)
    report, = (item for item in case.mine() if item.get("report") == "analysis")
    retained = [item for item in report["findings"] if all(item.get(k) == v for k, v in FINDING.items())]
    return {"status": report["status"], "retained": len(retained), "total": len(report["findings"])}


def posting(case, uncertain):
    case.start()
    if uncertain:
        case.connection.add_comment.side_effect = TimeoutError
        case.connection.contains.side_effect = [False, TimeoutError]
    else:
        case.connection.current.side_effect = [case.post, None]
    status = case.deliver()
    return {"status": status, "writes": case.connection.add_comment.call_count}


def run(name):
    probes = {
        "fabricated-test": (ReportCase, fabricated, "tug-acceptance-report"),
        "blocked-finding": (FeatureFlagTests, blocked, "tug-analyse-code"),
    }
    if name in ("lost-permission", "uncertain-post"):
        from test_comments import CommentTests

        cls, skill = CommentTests, "tug-post-comment"

        def probe(case):
            return posting(case, name == "uncertain-post")
    else:
        cls, probe, skill = probes[name]
    case = cls()
    try:
        case.setUp()
        result = probe(case)
        case.tearDown()
    finally:
        if not case.doCleanups():
            raise RuntimeError("Fixture cleanup failed")
    import tugboat

    path = Path(tugboat.__file__).parent / "skills" / skill / "SKILL.md"
    return {"case": name, "prompt": skill, "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "observed": result}


if __name__ == "__main__":
    print(json.dumps(run(sys.argv[1]), sort_keys=True))
