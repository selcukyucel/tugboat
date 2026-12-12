# Tugboat implementation plan for team decisions and recovery

**Proposed on 12 December 2026 against Tugboat 0.65.0.** This plan covers planning through release review and incident follow-up. Tugboat 0.66.0 includes phases 1 and 2. Version 0.67.0 adds the Phase 3 decision workflow. Version 0.68.0 adds assumption tracking, local review reminders and reassessment. Version 0.69.0 adds time-limited risk exceptions. Version 0.70.0 adds read-only recovery guidance.

**Goal** — When work cannot proceed as expected, show the team what happened, who can decide, and what can continue. Keep the reasons available when the team returns to the work.

## Implementation status

| Phase | Status | Remaining verification |
|---|---|---|
| 1 | [Read-only options](../README.md#compare-options-for-a-story) passed local Jira and GitHub examples. | Exercise the skill with live agent tools. |
| 2 | [Independent questions](../README.md#keep-story-questions-open) passed the two-clone handover and conflict tests. | Repeat with real team accounts and live agent sessions. |
| 3 | [Personal decisions](../README.md#confirm-a-decision) support signed responses, conditions, check evidence and explicit resolutions. | Test with live team accounts. External reviews and additional response types remain open. |
| 4 | [Local review reminders](../README.md#local-review-reminders) use the original opening time, signed deferrals and an optional team calendar. | Assumption tracking and targeted reassessment passed local tests. A live team trial remains open. |
| 5 | [Time-limited exceptions](../README.md#review-a-temporary-risk-exception) preserve the technical results. | Verify the workflow with live reviewers. |
| 6 | [Recovery preview](../README.md#recover-interrupted-work) released in 0.70.0. The [isolated team trial](phase-6-team-trial.md) covers all nine cases. | Two real participants and live sessions in each agent tool remain unverified. |

The Phase 2 trial used two temporary signing identities and a local Git remote.
Piper verified the published reports without treating them as claims or handovers.
Answers remain advisory. The implementation preserves conflicting answers for review.

## First demonstration

The checkout story depends on a delayed pricing service. Product has not decided whether to show an estimated fee. Engineering also needs to verify how the service rounds tax.

> **SHOP-123 · Two open questions**
>
> - **Product** — May checkout show an estimate? The agreed criteria require the actual fee.
> - **Engineering** — How does the service round tax? The example response does not establish a rule.
> - **Can continue** — Layout and accessibility checks with sample data.
> - **Waiting** — The displayed amount, rounding logic and live integration test.
> - **Recommendation** — Use sample data for layout only. This preserves the current scope while Product considers the alternatives.
> - **Next action** — Ask Product whether an estimate is acceptable.

| Option | Benefit | Cost or risk | What would change the choice? |
|---|---|---|---|
| Wait for the service | Avoid temporary code | Delay the whole story | A confirmed delivery date |
| Use sample data | Continue independent work | Live integration stays untested | A working test environment |
| Split the story | Deliver a smaller change | Product must agree to the smaller scope | A separately testable outcome |
| Use a feature flag | Keep incomplete work hidden | Someone must maintain and remove the flag | Verified coverage of every entry point |
| Use another source | Remove the dependency | Prices could differ | Verified agreement between both sources |
| Defer the feature | Protect other release work | Delay customer value | Product's priorities |

A team member can combine options or propose another one. Tugboat should show only relevant alternatives in a real session.

**End-to-end result** — Product permits an estimate on iOS after QA verifies its label. Android still waits. The tax question remains open. A new build cannot answer either question. When the service becomes available, Tugboat identifies which decisions need review.

## Design boundaries

- Ordinary questions stay conversational. Offer a record when uncertainty affects scope, coordination, risk, delivery or verification. A user can also raise a question directly.
- The agent compares options and explains trade-offs. Python validates records, calculates state and checks evidence. Neither chooses for the team.
- Separate the person reporting an answer, the person responsible for follow-up and the person authorised to decide. A task claim or module owner can suggest a contact.
- Keep technical results, human decisions and permission to act separate. A decision never runs a command, changes a policy or marks a check as passed.
- Keep the five existing developer checkpoint choices and their report prerequisites. A team question can arise before any report exists.
- Keep architecture decisions under `tug decision`. A task can link to an accepted architecture decision. A lasting rule or architecture change still follows the existing proposal process.
- Use the existing agent connections, Python standard library and team repository. Evaluate waiting times on demand. Add no hosted service or background polling.
- Keep tracker comments and record publication under their existing separate confirmations. Keep release operations, automatic escalation messages and tracker transitions outside this work.

## Delivery sequence

Each row describes a usable increment. The detailed work items follow in implementation order. The identifiers apply only to this plan.

| Phase | Deliverable | Depends on | Demonstration |
|---|---|---|---|
| 1 | Advice during planning or review | Existing story and check data | Compare realistic alternatives without changing a task |
| 2 | Multiple questions with persistent history | 1 | Resume two questions after a new session and handover |
| 3 | Decisions, conditions and disagreements | 2 | Approve part of a change while keeping the rest open |
| 4 | Assumptions, waiting and reconsideration | 3 | Revisit a workaround when its dependency arrives |
| 5 | Risk acceptance and reporting | 3 and 4 | Show a failed test beside an authorised exception |
| 6 | Recovery and team trial | 2 through 5 | Recover a disrupted task without losing work or objections |

### Phase 1 — Compare options before a decision

**D01 · Build the first example.** Add local Jira and GitHub examples for the delayed service. Include missing evidence, conflicting advice and one routine story. Use the same story evidence for each comparison.

**D02 · Present alternatives.** Add a built-in skill and a read-only `tug options <story>` preview. The agent supplies a structured draft through standard input. Reuse story readiness, related repositories, ownership, risks and current test results when available.

Show facts, sources, assumptions, missing information, affected work and reversible choices. Compare each option against the same constraints. Include a benefit, cost, risk and verification step. Allow a custom or combined option. Explain a recommendation only when evidence supports it. Otherwise identify the most useful missing fact.

**D03 · Challenge risky requests.** When someone proposes skipping a relevant test, show the affected components and the missing evidence. Offer permitted alternatives. Preserve existing restrictions. Avoid repeated warnings after an answer unless relevant facts change.

**Exit test** — The delayed service example works before task start. The preview creates no claim, record, branch or tracker write. An ordinary question creates no new prompt. The routine story follows today's workflow.

### Phase 2 — Keep independent questions open

**D04 · Specify the record format.** Extend the [team repository contract](team-repo-contract.md) with a versioned event for task questions. Check compatibility with [version 2](team-repo-contract-v2-draft.md) and Piper before enabling shared writes. Keep existing task events and report formats readable.

**D05 · Calculate state from events.** Add a separate calculation for questions. The current [task calculation](../src/tugboat/taskstate.py) keeps one pending checkpoint choice. Later workflow events can clear that choice. Calculate open questions independently of the latest checkpoint and task step.

**D06 · Connect the daily workflow.** Add `tug question open`, `list`, `show` and `respond`. Accept a saved story before a claim exists. Link it by tracker, full story key and affected repositories when work starts. Show outstanding questions in the brief, status, handover and resume. Include a count and one next action. Keep details available on demand.

**D07 · Preserve history across machines.** Reuse record validation, secret scanning, signed publication and verified reads. Test duplicate delivery, concurrent answers, interrupted publication, incomplete sync and six-month expiry. Use two temporary clones before a live team trial.

**Exit test** — Open two questions. Answer one. Run checks, shorten the conversation, publish and resume on another machine. The second question still has its owner, scope and reason. An unrelated checkpoint choice changes neither answer.

### Phase 3 — Record what the team decided

**Development status** — The team policy now supports opt-in terminal confirmation for each repository.
Local tests cover both contracts, separate SSH signatures, conditional approval, failed checks and disagreements between two checkouts.
The current actions cover approval, rejection, objection, evidence confirmation and resolution.
Version 0.67.0 also supports delegation, escalation, deferral and withdrawal.
The external review route remains disabled. The remaining response types below are planned.

**D08 · Define decision authority.** Propose an optional team policy through the team repository review process. Map decision types and scope to roles, accounts, required reviewers, substitutes and escalation routes. Support one authorised person, all required roles or a designated final decision maker. Make unresolved ownership visible.

**D09 · Implement the response table below.** Require the exact question, proposed terms, affected scope and an explicit response. Preserve the reason for the choice. Show unresolved conditions and the next person responsible. Keep unmentioned work pending.

**Authority test** — A developer records “Product agreed” and signs the record. Tugboat shows a reported answer. Only verified confirmation from the authorised account can satisfy the Product condition.

**D10 · Handle disagreement.** Show agreed facts, disputed assumptions, alternatives, objections and remaining risks. If required reviewers disagree, keep the disputed scope open. Apply a designated final decision only where policy allows it. Preserve dissent after resolution.

**Exit test** — Product accepts iOS subject to a QA check. Engineering objects to Android. A verified QA result for the iOS build satisfies only the matching condition. The objection remains visible. A manager outside the configured role cannot close the Android question.

| Response | Effect on work |
|---|---|
| Approve | Resolve the named scope once authority and required evidence are verified. |
| Approve with conditions | Keep the dependent action waiting until all named conditions hold. |
| Approve part | Apply the answer only to the named subset. Keep the remainder open. |
| Reject | Close the proposal. Show which work now needs another approach. |
| Defer | Keep the question open with a review date or event. |
| Request information | Name the missing evidence and the person who will obtain it. |
| Request an experiment | Record its limits, success criteria and review point. The outcome returns for a decision. |
| Delegate | Route the question to an eligible substitute within policy limits. |
| Escalate | Refer the unresolved issue to the next eligible person. |
| Accept risk | Apply the separate exception checks in phase 5. |
| Propose another option | Add or combine alternatives. Require a decision on the revised terms. |
| Withdraw | End the decision's effect. Identify dependent work that needs review. |
| Reopen | Start a new review linked to the earlier answer and its reasons. |

A timeout, greeting or ambiguous reply selects nothing. A clear reply to one question cannot resolve another. Partial and conditional answers can apply together.

### Phase 4 — Manage uncertainty and delays

**D11 and D13** — [Assumption tracking and review](../README.md#track-an-assumption) use explicit links to local observations and published evidence.
Status, resume, question review and QA preparation report affected work. A tracker refresh requires input from the tracker connection.
Existing personal decisions retain their original scope and team revision checks.

**D12 in version 0.68.0** — Status, question history and current stand-up drafts show local reminders.
Clock tests cover holidays, weekends, local midnight and missing opening records. No reminder sends a message or changes a decision.

**D11 · Track material assumptions.** Capture the statement, source, confidence, impact if wrong, verification method, owner and dependent work. Use the existing planning risk report to suggest checks. Distinguish unverified, confirmed, disproved and outdated assumptions. Record the evidence for each change.

| Example | Suggested response |
|---|---|
| Reuse an existing colour for a reversible draft | Continue without a formal interruption. |
| Assume tablets are outside the agreed scope | Ask Product. Continue unaffected phone work. |
| Assume the migration preserves all user data | Require verification before recommending release. |

**D12 · Track waiting.** Calculate elapsed time from the original request. Use the team's time zone, working days, holidays and thresholds when configured. Otherwise show elapsed time without inventing a deadline. Reassignment preserves the waiting history. Show the nominated substitute, next escalation and delivery impact at status, session start and stand-up.

Handle an absent owner, a departed developer, an unanswered request, missing QA capacity and a missed dependency date. Detect circular escalation routes. If no eligible person exists, report the missing owner. A deadline never grants authority.

**D13 · Reassess decisions.** Link each decision to relevant criteria, dependency states, commits, rules, assumptions or dates. Compare these inputs on fresh reads, resume, review and QA preparation. Show the changed fact, previous reason and affected work. Preserve unrelated decisions. A partial read cannot confirm a change or satisfy a condition.

**Exit test** — Advance a test clock across a weekend and holiday. Show one overdue question and the correct substitute. Refresh the delayed service status. Request review of the temporary workaround only. Verify that no message was sent.

### Phase 5 — Separate accepted risk from technical results

**Version 0.69.0** — The [Phase 5 workflow](../README.md#review-a-temporary-risk-exception) binds personal signatures to an explicit exception and its published failure.
Checkpoint, QA, progress and release reports show both facts. Team policies allow exceptions only for named sources and adopted rules.
The release checks remain independent. A live team trial remains outstanding.

**D14 · Validate exceptions.** Let the team identify which rules allow exceptions and who can accept each risk. Treat missing authority or unspecified exceptions as ineligible. Keep secret checks, permissions and required evidence intact.

Require a specific finding, scope, reason, impact, mitigation, authorised person, corrective action, owner, review date and expiry. Expire the exception when its time ends. Reassess it if its scope, evidence or governing rule changes. Require a new decision for an extension.

**D15 · Report both facts.** Show original results beside decisions in the checkpoint, QA pack, story progress and release report. Include outstanding conditions and follow-up dates. Preserve the existing checks for candidate commits, approval, test coverage and missing repositories. A release decision records what people decided. Tugboat does not deploy software.

**Exit test** — QA fails on commit A. The authorised person accepts a permitted risk for A. Every report still shows the failure. Commit B inherits neither approval nor a passing QA result. An expired exception cannot support a recommendation.

### Phase 6 — Guide recovery and run the team trial

**D16 · Prepare recovery options.** Build a read-only timeline from claims, decisions, reports, story changes and Git history. Show verified facts separately from inferred relationships. For each option, identify preserved work, consequences and checks to repeat.

| Disruption | Expected guidance |
|---|---|
| Wrong story or branch | Identify local changes and the correct task. Offer a safe transfer plan. |
| Incorrect requirements | Trace affected criteria, decisions, code and tests. Request corrected scope. |
| Review of an earlier commit | Identify both commits. Request review of the candidate. |
| Agent misunderstood an answer | Compare the agreed terms with the actual change. Suggest a correction. |
| Duplicate implementation | Compare both branches, owners and test results. Offer consolidation options. |
| Missing workflow step | Identify the earliest missing evidence and the checks that depend on it. |
| Reopened story | Restore available context. Reassess changed requirements and previous results. |
| Production incident | Link known changes and decisions. Compare containment, rollback and repair options. |

**D17 · Verify recovery and adoption.** Test each case with uncommitted work and incomplete history. Preserve the working tree, claims and prior records during diagnosis. Never reset, revert, reassign or post automatically. Offer the existing bug learning process after a confirmed fix.

**Exit test** — Two people answer the same question while offline. They reconcile the conflict after sync. A third session shows both answers, the resolution and the remaining work. Repeat with a removed signer and missing evidence. The disputed approval cannot silently take effect.

## Implementation details

### How to calculate a decision

1. Give each question a stable ID. Give each response a separate event ID.
2. Record the author, task, affected work, time and policy revision with each event.
3. Link each response to the exact proposal revision and prior events the author saw.
4. Store short reasons and evidence references. Exclude transcripts, secrets and unnecessary personal data.
5. Validate scope, authority, required roles and conditions independently.
6. Combine compatible answers for separate scopes. Show conflicting answers for overlapping work.
7. Require an authorised resolution that names both conflicting events. Never select a winner by timestamp.
8. Recalculate affected work when evidence changes. Preserve the earlier decision and its original reason.

A work item can depend on several questions. Recommend progress only where all applicable conditions hold. If the scope is unclear, identify the uncertainty before recommending dependent work. Independent work remains available under the existing rules.

### How to verify who decided

A verified signature identifies the account that signed the record. It cannot prove that another person agreed. Product and QA can continue using their normal tools.

- A developer can record a reported answer and its source. Display it as reported until verified.
- For team authority, match the actual signer's verified account to the approved policy and the exact terms. Require a separate human confirmation that shows those terms. Routine publication of a batch of records cannot supply that confirmation.
- For people without Tugboat, support a review of the exact proposal through the team repository. Verify the reviewer, revision and current approval independently through an authenticated source. D08 must test that source before enabling this route. If verification is unavailable, retain the reported status.
- Treat tracker comments, forwarded messages, agent summaries and names in text as evidence only. Never infer authority from job titles or who holds the task.

### Compatibility and retention

- Specify how older readers handle the new records before enabling writers. Test both existing contracts, mixed versions and unsupported readers. Use a contract upgrade if older clients could silently miss required restrictions.
- Introduce readers first. Enable new writes per project after compatibility checks. Keep older projects on the existing workflow. Disabling new writes must preserve visibility of existing questions.
- Retain the six-month record window. Include a current summary of unresolved work at checkpoints and handover. Warn before relevant evidence expires. A summary cannot renew approval.
- After long inactivity, show missing history as unverified when records are unavailable. Never infer closure from absence. Propose lasting decisions through the existing team review process.

### Where the work belongs

| Work | Starting points in `src/tugboat/` |
|---|---|
| Advice and agent prompts | `cli.py`, `skills/`, `hostfiles.py`, `storyreview.py`, `inversion.py` |
| Record formats and sharing | `records.py`, `recordcheck.py`, `recordstore.py`, `recordverify.py`, `publish.py`, `expire.py` |
| Question history and scope | New `questions.py` and `questionstate.py`, alongside `taskstate.py`, `brief.py` and `taskstart.py` |
| Authority and conditions | New `decisionpolicy.py`, with `profile.py`, `estate.py`, `signing.py` and `checkpoint.py` |
| Changed evidence and reports | `storychanges.py`, `acceptance.py`, `qapack.py`, `storyreport.py`, `reportpage.py` |

## Verification and rollout

1. Start with D01 through D03 in one reviewable change. Keep the first preview independent of the new record format.
2. Add focused tests for each work item. Use temporary repositories, fixed clocks and local examples for both Jira and GitHub.
3. Run `uv run python -m unittest discover -s tests` after each phase.
4. Repeat the examples in Claude Code, Copilot CLI and Copilot in VS Code.
5. Trial the advice and handover flow with one developer and two clones.
6. Run a separate trial with two real accounts before claiming that shared authority works.
7. Record passed, failed, blocked and untested scenarios separately. Check that routine work still needs no extra decision.
8. Document the commands, example policies, limits, upgrade and recovery steps before enabling shared use.

**Proposed defaults** — Start with advice only. Let each team define authority, response times and permitted exceptions. Without those settings, show missing information and preserve existing safeguards.

**First implementation target** — Demonstrate the pricing service example and a routine story side by side. The first should expose a useful choice. The second should proceed without an extra interruption.
