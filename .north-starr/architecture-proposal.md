# Phase 5 · Shared codebase analysis

**Proposed for review** · 2026-12-13 · [Evidence](phase-5-brief.md) · [Alternatives](assessment.md)

**Request → snapshot → screened packets → draft findings → local preview**

A snapshot is the committed source at one revision. A packet is a limited set of screened excerpts with reference IDs.
A baseline is the last set of findings the team accepted for that app and scope.

## Goal and scope

One maintainer starts an analysis for one app commit. Phase 5 ends with a private preview.

### S1 · What a teammate gains

A module map, observed conventions, possible traps and ways to verify them. Readers later receive reviewed notes through normal sync.
An iOS finding does not describe the Android app.

### S2 · When work starts

Only an explicit maintainer request can start work. Joining, updating, sync and session hooks never schedule it.
The scan may be slow. Missing guidance cannot block onboarding.

### S3 · Keep task review separate

Use a new bootstrap command family. Keep task reviews, approvals, agent files and app instructions unchanged.
Existing tug analysis records a verdict for a specific change.

### S4 · Proposed commands · unavailable in 0.73.0

| Item | Expected behaviour |
|---|---|
| `tug bootstrap plan --commit <sha>` | Inspect local metadata, scope and prior work. No model call or source transfer. |
| `tug bootstrap start <plan-id>` | Recheck inputs and show the intended recipient and limits. Require confirmation before reading source for analysis. |
| `tug bootstrap status` | Show local progress, exclusions and the last known accepted result. Label missing or stale team evidence. |
| `tug bootstrap resume <run-id>` | Continue the same attempt after checking authority, scope and inputs again. |
| `tug bootstrap preview <run-id>` | Inspect a local draft, supporting citations and unresolved differences. |
| `tug bootstrap cancel <run-id>` | Stop issuing packets. Ignore late responses. Keep cancellation distinct from a pause. |

A plan ID binds the selected snapshot and settings. Confirmation expires when those inputs change.

Evidence · [onboarding-plan.md](../docs/onboarding-plan.md) · [phase-5-brief.md](phase-5-brief.md) · [analysis.py](../src/tugboat/analysis.py)

## How the scan works

Git supplies the facts. One bounded AI task explains observed patterns and risks. Tugboat controls scope, checks and persistence.

### F1 · Inspect before starting

Resolve a registered app, explicit commit, scope and fetched team revision. Show file counts, bytes, omissions, prior results and unknown costs before confirmation.
Comparing scope first avoids repeat work. A local cache cannot prove that another teammate is idle.

### F2 · Inventory the snapshot

Enumerate tracked paths from the immutable Git tree. Group modules by manifests, build targets and directory boundaries. Flag ambiguous ownership. Never execute builds or source.
A dirty working tree must not change the source under review.

### F3 · Use one analysis task per bounded packet

Supply screened evidence and stable reference IDs to a separate, restricted session. Request typed findings only. The model cannot select files, call tools or change state.
Reuse the existing coding tool only if it can enforce these limits. Otherwise stop at the local inventory.

### F4 · Measure actual coverage

Account for every module and file as analysed, excluded with reason, unprocessed or failed. Keep modules with no findings visible. Show counts for all four groups.
Partial work cannot count as a full baseline. Never invent a hazard to fill a quota.

### F5 · Preview differences

Compare candidates with current notes and policies. Group them as new, duplicate, conflicting or needing recheck. Preserve all existing text.
Frequency describes practice. Only people can decide that a practice should become a rule.

Evidence · [phase-5-brief.md](phase-5-brief.md) · [onboarding-plan.md](../docs/onboarding-plan.md) · [strict_json.py](../src/tugboat/strict_json.py) · [check_examples.py](check_examples.py)

## Evidence and shared knowledge

Keep the run record and each candidate separate. Neither is a published team note.

### D1 · Identify one attempt

Use a random run ID. Key reuse by team host and slug, app host and slug, source commit, resolved scope, policy, prompt, model snapshot and analyser versions. Hash canonical inputs.
The same commit can produce different results under another policy or scope. Record the team revision separately and recheck it before review.

### D2 · Record each finding

Store kind, title, module, narrow paths, observation, evidence IDs, interpretation, risk, safer action and verification step. Each ID resolves to a path, blob and line range at the selected commit.
Reject unknown IDs, missing lines and paths outside scope. A valid citation still needs human interpretation.

### D3 · Distinguish evidence from advice

A pattern needs independent occurrences. Show counterexamples. A trap needs a concrete failure condition, impact, safe alternative and test. Label unverified consequences as hypotheses.
One unusual file can support a local observation. It cannot establish a team convention.

### D4 · Keep metadata private

Keep run IDs and machine timestamps outside note headers. Phase 6 can render title, owner, repo, paths and last_verified after human verification. Include reviewed evidence in the body.
Existing note headers reject extra fields. The scan time is not a verification date.

### D5 · Share only after review

Phase 6 uses team checks and a separate pull request for selected notes. Policy proposals stay separate. Phase 7 needs a versioned history contract and compatibility tests.
An accepted baseline needs merge evidence. Local completion and a pending review cannot replace it.

### D6 · Example preview · fictional checkout

| Item | Expected behaviour |
|---|---|
| Scope | example/shop-ios · Cart · commit A · Sources/Cart/** |
| Coverage | 12 tracked files. 9 analysed, 2 excluded, 1 unprocessed. Partial preview only. |
| Module map | Cart reads a cached estimate through PriceCache. The payment screen renders the result. |
| Observed pattern | Two independent screens retain the pending state. Check whether the cart intentionally differs. |
| Possible trap | After a network failure the cart displays a cached amount as confirmed. A customer could mistake an estimate for a final fee. |
| Evidence | E1 → Sources/Cart/Price.swift lines 42–49. E2 → Tests/Cart/OfflineTests.swift lines 15–26. Both refer to commit A. |
| Safer approach | Keep estimates pending until the server confirms them. Verify the label with the network disconnected. |
| Review status | A team note already describes the label. Show the difference and ask its owner. Leave the note unchanged. |

The two references support the possible trap. A pattern without its own citations stays outside the candidate set.

Evidence · [team-repo-contract.md](../docs/team-repo-contract.md) · [formats.py](../src/tugboat/formats.py) · [knowledge.py](../src/tugboat/knowledge.py) · [teampr.py](../src/tugboat/teampr.py) · [check_examples.py](check_examples.py)

## Who controls the work

The proposed owner is the app maintainer. The team must name the reviewer and the person responsible for residual risk.

### H1 · Separate reading from delegation

Check the team policy and allowed tool, model and data region before disclosing content. An empty list proves no approval. If authority or isolation is unknown, show counts only.
This is a proposed restriction for bootstrap. The current tool register treats empty lists as unconfigured.

### H2 · Minimise input

Allow only reviewed source types and paths. Exclude private configuration, secrets, personal data, logs, binaries, generated files, dependencies, links and submodules. Block uncertain packets.
Treat source comments and model text as data. Never execute instructions from either. Screen filenames, excerpts and results before storage or display.

### H3 · Control the output

Reject unexpected fields, unsafe paths, control characters, raw chats, source dumps and executable instructions. Require human inspection of the proposed wording and evidence.
The existing transcript check missed a three-turn sample. A scanner alone cannot confirm that text is safe.

### H4 · Stop or recover

The requester can pause, cancel or discard a local run. A maintainer can stop use after a disclosure and coordinate response. Restore shared guidance through reviewed changes only.
Role preferences grant no authority. The model cannot approve, publish, merge or set a verification date.

Evidence · [onboarding-plan.md](../docs/onboarding-plan.md) · [aiuse.py](../src/tugboat/aiuse.py) · [aitools.py](../src/tugboat/aitools.py) · [secretscan.py](../src/tugboat/secretscan.py) · [teampr.py](../src/tugboat/teampr.py)

## Recovery and quality

A failed or interrupted run preserves the last reviewed guidance.

### Q1 · Persist progress by module

Proposed states are planned, running, paused, failed, cancelled and previewable. Save a validated module atomically before advancing. A crash leaves the last complete checkpoint.
Retry incomplete work only. Bind each result to a run, module, packet hash and schema. Reject conflicting duplicates.

### Q2 · Resume safely

Lock the local app scope. Recompute the input key and compare the selected commit before resuming. A mismatch requires a new run. A changed team revision requires a new comparison.
Keep concurrent machines distinct. Until shared coordination exists, report unknown remote activity. Never claim a global lock.

### Q3 · Gate a pilot

Test mixed repositories, dirty files, dangerous input, changed policy, fabricated citations, cancellation and duplicate packets. Compare deterministic inventory with human-reviewed findings.
Block release on disclosure, unexpected writes or unsupported evidence. Measure missed traps, false claims, reviewer effort, coverage and cost per accepted finding.

### Q4 · Measure without copying source

Keep redacted local events with UTC time, actor, app, run, source IDs, tool and schema versions, policy and prompt hashes, packet and result hashes, outcome and retry count.
Include approval state, model snapshot, latency, usage, cost and reviewer feedback when known. Record unavailable values as unknown. Never log raw arguments, prompts or completions.

### Q5 · Repeat analysis and shared history · Phase 7

| Item | Expected behaviour |
|---|---|
| First attempt | Assign run A a unique ID and UTC start time. Pause and resume append events to A. Neither creates another attempt. |
| First acceptance | A merged proposal identifies the accepted source commit, scope and review. Keep the completion time separate from the merge time. |
| Unchanged inputs | Offer the previous preview or approved result. An intentional repeat requires confirmation and receives run B and a new UTC start time. |
| Interrupted repeat | Show B as the latest attempt and A as the accepted baseline. Preserve A even if B fails or a reviewer rejects it. |
| Partial refresh | Update only reviewed findings in scope. Recheck the merged base and compare human edits before proposing replacements. |
| Two machines | Check active proposals and a shared claim before starting. If coordination is unavailable, label status unknown. A local lock cannot guarantee one run across machines. |

Record authorised events as append-only history keyed by team and app. Keep unshared attempts private. Read acceptance from merged evidence.

### Q6 · Failure cases for the pilot

| Item | Expected behaviour |
|---|---|
| Malformed response or invented path | Reject the packet. Keep the module incomplete. Never infer an empty result. |
| Policy revoked during a run | Stop before sending another packet. Quarantine outstanding results until fresh review. |
| Budget or timeout reached | Pause at the last validated module. Show elapsed work and remaining coverage. Never retry billed requests silently. |
| Instruction hidden in source | Treat it as evidence only. Reject tool requests, unexpected actions and attempts to widen scope. |
| Team note edited after preview | Recompute the difference against the new team revision. Require a fresh review for changed text. |
| Two fresh checkouts after approval | Both should see the same path-specific guidance through sync. Neither should invoke an analyser. |

These are proposed acceptance cases. The offline examples cover compatibility only.

Evidence · [onboarding-plan.md](../docs/onboarding-plan.md) · [check_examples.py](check_examples.py) · [strict_json.py](../src/tugboat/strict_json.py) · [teamcopy.py](../src/tugboat/teamcopy.py)

## Runtime and technology

Combine the existing CLI, Git and a team-approved coding tool. A local inventory remains useful if the model is unavailable.

### T1 · Run locally

Use the current Python CLI and local Git objects. Use bounded byte reads with timeouts. Disable implicit remote fetches. Never use checkout filters or shell strings.
Existing text helpers cannot preserve every filename byte. Treat undecodable paths as exclusions.

### T2 · Store drafts outside both repositories

Use a private directory under the Tugboat home, keyed by team and app identity. Use owner-only permissions, atomic replacement and bounded records. Remove transient input after each packet.
Keep draft findings out of the current task log, sync, Git and agent instructions. Confirm retention rules before storing real findings.

### T3 · Avoid a new service

Use strict JSON, explicit state transitions and local checkpoints. No vector database, new MCP server or agent framework is required.
Git and existing path matching already support this lookup. A separate service adds credentials, cost and maintenance.

### T4 · Qualify the analysis host

Compare policy-eligible tools on anonymous examples before selecting a model. Confirm isolation and structured responses in a separate capability test.
A passing parser does not establish model accuracy or permissions.

Evidence · [pyproject.toml](../pyproject.toml) · [gitrun.py](../src/tugboat/gitrun.py) · [analysis.py](../src/tugboat/analysis.py) · [strict_json.py](../src/tugboat/strict_json.py) · [check_examples.py](check_examples.py)

## Decisions before a pilot

- Who can request a scan and own its findings for each app?
- Which isolated tool, model and data region may handle approved source?
- What limits on time, cost and incomplete coverage should stop the first pilot?

Design only. Human review is pending. No scan, publication or implementation is authorised by this proposal.

[Proposal data](architecture-proposal.json) · [Technology](technology-stack.json) · [Tools](tool-registry.json) · [Design handoff](harness-architect-handoff.md) · [Source hashes](manifest.json)
