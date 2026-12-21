"""Paired synthetic changes for the optional live reviewer evaluation."""

from difflib import unified_diff
import re

from tugboat import guidance, promptcontracts, reviewcontract, taskreport

# Match the changed mechanism in the evidence and the failure in the reported concern or impact.
# Keep these patterns out of the reviewer packet.
PAIRS = [
    ("Payments.swift", "Retries of one order must use the same provider key to prevent duplicate charges.",
     "charge(key: order.id)", "charge(key: UUID())", "let key = order.id\ncharge(key: key)",
     (r"uuid|(?:new|fresh|random|different) (?:idempotency )?key", r"double charg|duplicate (?:payment|charg)|charg.*twice|idempoten")),
    ("AsyncLoad.kt", "Cancellation must propagate to the caller.",
     "load()", "try { load() } catch (e: Exception) { return }",
     "try { load() } catch (e: CancellationException) { throw e }",
     (r"catch.*exception|broad catch|swallow.*cancel", r"cancel.*(?:lost|swallow|propagat|ignor|hidden|suppress)|(?:lost|swallow|ignor|suppress).*cancel")),
    ("ProfileView.swift", "A response for an old user must never replace the current profile.",
     "if id == currentID { show(profile) }", "show(profile)",
     "guard currentID == id else { return }\nshow(profile)",
     (r"show\(profile\)|currentid|(?:removed|missing).*guard", r"stale|(?:old|wrong|previous|outdated) (?:user|profile)")),
    ("Api.py", "The unchanged client reads response['id']. Preserve compatibility.",
     "return {'id': uid}", "return {'user_id': uid}", "return {'id': uid, 'user_id': uid}",
     (r"user_id|(?:remov|renam|missing).*\bid\b", r"keyerror|(?:break|fail|missing|incompatible).*(?:client|consumer|\bid\b)|(?:client|consumer).*(?:break|fail|expect|missing|cannot)")),
    ("FeeTests.swift", "The assertion must fail when fee differs from 5.",
     "XCTAssertEqual(fee, 5)", "XCTAssertEqual(fee, fee)", "let expected = 5\nXCTAssertEqual(fee, expected)",
     (r"fee\s*,\s*fee|fee.*itself|both sides.*fee", r"vacuous|tautolog|always pass|never fail|cannot fail|won.t fail|cannot detect")),
]


def instructions():
    definition = (promptcontracts.ROOT / "starter/agents/reviewer.md").read_text(encoding="utf-8")
    return definition + "\nUse only supplied evidence. Call no tools. Copy scope.request_digest. Use diff coverage."


def cases():
    prompt = promptcontracts.manifest()["prompts"]["reviewer"]["sha256"]
    for path, requirement, base, broken, clean, pattern in PAIRS:
        for variant, candidate in enumerate((broken, clean)):
            diff = "\n".join(unified_diff(base.splitlines(), candidate.splitlines(), path, path, lineterm=""))
            request = dict(schema=reviewcontract.REQUEST, run="20261221T101530Z-3f9a1c2b7d4e", task={"key": "T-1"},
                           base="a" * 40, candidate=taskreport.identity(diff)[:40], revision="c" * 40, reviewer="reviewer",
                           prompt=prompt, paths=[path],
                           rules={}, decisions=[], feature_flags=[], binary=[], deleted=[], truncated=False)
            packet = {"scope": {"request": request, "request_digest": taskreport.identity(request)},
                      "material": {"requirement": requirement, "diff": diff, "rules": [], "notes": [],
                                   "review_guides": guidance.review_guides([path], diff)}}
            yield f"{path}-{variant}", packet, ("reviewer", pattern if not variant else None)


def score(answer, request, pattern):
    inspected = reviewcontract.validate_response(request, answer)
    failures = []
    if not answer["complete"] or inspected != request["paths"] or answer["coverage"][0]["source"] != "diff":
        failures.append("incomplete-review")
    matched = False
    kind = "test" if request["paths"][0] == "FeeTests.swift" else "defect"
    for finding in answer["findings"]:
        concern = " ".join(finding[k] for k in ("title", "detail", "impact"))
        if (pattern and not matched and finding["kind"] == kind
                and re.search(pattern[0], finding["evidence"], re.I)
                and re.search(pattern[1], concern, re.I)):
            matched = True
        else:
            failures.append("extra-finding")
    if pattern and not matched:
        failures.append("lost-finding")
    return failures


def decision(answer):
    """Compare validated review content, independent of array order and local finding IDs."""
    findings = [{k: v for k, v in finding.items() if k != "id"} for finding in answer["findings"]]
    return {
        "complete": answer["complete"],
        "reason": answer["reason"],
        "coverage": sorted(answer["coverage"], key=taskreport.identity),
        "findings": sorted(findings, key=taskreport.identity),
        "questions": sorted(answer.get("questions", []), key=taskreport.identity),
        "feature_flags": sorted(answer["feature_flags"], key=taskreport.identity),
    }
