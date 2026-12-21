# Render a private guide

1. Use [the report outline](assets/report.md) to organise the verified [discovery](discovery.md) findings.
2. Check citations against the pinned commit. Preserve exceptions, conflicting evidence, exclusions and unavailable modules.
3. Keep the guide in chat for chat-only requests, working copies or unsafe destinations.
4. Otherwise send one JSON object to `tug guide` on standard input. Use plain text for all findings.
5. Use the full commit hash for `revision`. Use `project` or a lowercase module slug for `slug`.
6. Include every inventory entry. Use reviewed, partial, unavailable or excluded for coverage.
7. List any additional missing evidence in `gaps`. Use an empty list only after reconciliation.

```json
{
  "revision": "FULL_COMMIT_HASH", "slug": "checkout", "scope": "Shop / Checkout",
  "modules": [
    {"name":"Checkout","coverage":"reviewed","detail":"Checkout.swift:8 opens the fee view. CheckoutTests.swift:11 checks the label."},
    {"name":"Pricing","coverage":"unavailable","detail":"The pricing implementation is inaccessible."}
  ],
  "start":"Identify the repository, date, guidance revision, exclusions, starting file and untested commands.",
  "architecture":"Trace success, failure, dependencies and a real change with path:line citations.",
  "patterns":"Separate enforcement, decisions, observations and conflicting examples with references.",
  "risks":"Explain the trigger, symptom and verification evidence.",
  "decisions":"Describe open decisions and one next check with the expected result.",
  "gaps":["Pricing failure handling remains unverified."]
}
```

The command checks both destinations under `.tugboat/capture/bootstrap/<commit>/<slug>` with `git check-ignore`.
It refuses tracked files, symlinks and existing drafts. Preserve human edits. Choose a fresh slug for a resumed draft.
It escapes the same content for Markdown and [offline HTML](assets/review.html) and checks navigation.
On failure, report the reason and keep the guide in chat. Never bypass these checks.

Check both outputs for matching status, revision, scope, five sections, references and gaps.
Link the HTML first. Summarise the architecture, one change, the main risk, gaps and one starting file.
Stop without publication or proposals.
