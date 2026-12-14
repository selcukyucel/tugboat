# Tugboat knowledge integrity plan

**Proposed work after 0.76.0**

An agent can follow every governance rule correctly and still produce the wrong implementation because Tugboat supplied outdated knowledge.
The first goal is to withhold a note from normal agent context when Tugboat cannot establish that its reviewed evidence still applies.
The [team guide](tugboat-team-setup.html#knowledge-integrity) documents the current behaviour.

In a temporary iOS project, the code changed from three login retries to zero.
After sync, the Codex hook and generated instructions could still surface the old title, and `tug notes` still offered the note.
The [note loader](../src/tugboat/knowledge.py) checks the note and matches its declared paths.
The [team copy](../src/tugboat/teamcopy.py) can also include note titles in its change report.
Both paths need to use the same eligibility check.

## Phase 1 · Check evidence before delivering notes

Phase 1 adds an opt-in evidence check for individual app repositories.
A reviewer can record evidence for a synced note or a capture draft. Bootstrap review records source evidence for the findings it proposes.
Lookup checks the committed and local files before offering the note.
See the [evidence format and setup steps](team-repo-contract.md#optional-knowledgeevidencejson).

1. Give each reviewed note version a reference to its evidence. Start with the app, source commit, exact paths and Git object IDs.
   Keep relevance paths separate from evidence paths. A note for a module can depend on a file elsewhere.
   Use a versioned evidence format. Test compatibility with both supported team contracts and notes that have only a verification date.
2. Compare the evidence with the active app checkout. Account for both committed and local changes to the evidence files.
   Check actual file contents at delivery time. A branch switch or local edit can happen after session sync.
   Reuse Git tree metadata where possible. Read only the evidence needed for the affected notes.
3. Apply the same result to the generated instruction file, startup reports, sync output and `tug notes`.
   List only currently verified notes in normal agent output. For withheld notes, show the status and reason without the title or claim.
   Use live lookup for note discovery so a saved list cannot go stale between sync and use.
   Review the read-only team copy and other ways an agent can reach it. Define which paths Tugboat controls on each tool.
4. Give maintainers an explicit way to inspect withheld notes and review the evidence. Include the owner, status and affected source paths.
   Backfill evidence through project review. A note without evidence starts as unverified, even if it has a recent date.
   Publish an upgrade and migration path before a team enables filtering. Older clients can still offer old notes.

| Status | What Tugboat can establish | Normal agent context |
|---|---|---|
| Verified | A reviewer verified this note version and its available evidence still matches the applicable scope. | Eligible when relevant |
| Needs verification | Relevant evidence changed or became unavailable. | Withhold |
| Unverified | The note has no usable record of verification. | Withhold |
| Disputed | Someone filed a conflict report that needs review. | Withhold for the affected scope |
| Conflicting | Review confirmed the contradiction. | Withhold for the affected scope |
| Superseded | The team approved a replacement. | Withhold the earlier version |
| Retired | The team removed the note from active guidance. | Withhold |

A file change triggers review. It establishes no contradiction by itself.
Missing files, shallow history and unavailable sources can prevent verification. Report the specific reason.
If sync fails, disclose that the team revision is cached. Assess local evidence separately and show when the cache last synced.
Agents with general file access may still find archived notes. The first release covers Tugboat’s own delivery paths.

## Phase 2 · Report conflicts and review corrections

The development workflow can save local reports, withhold the affected note and submit the report for team review.
Teammates receive the approved result after sync. A dismissal requires a reviewed change in the team repository.
The current workflow uses [GitHub review](team-repo-contract.md#optional-knowledgeconflictsidjson) to involve note owners.

1. Let an agent or developer report a suspected contradiction against a specific note version.
   Include the app, affected scope, observed revision and a reference to the evidence.
   Screen reports and show the developer a preview before sharing. Store references instead of copying source or chat text.
2. Acknowledge the report with an ID and a clear warning for the current session.
   Withhold the affected note from later Tugboat lookups on that checkout.
   An agent may already have read the note or retained it in a summary. Give it an explicit correction when available.
3. Reuse signed publication and team review for shared reports. Show the note owner a review queue and use an approved notification channel.
   Verify identity, note version and scope before a report changes what teammates receive.
   Combine duplicate reports. Keep different scopes separate so a conflict on one branch does not silence valid guidance on another.
4. Let the reviewer confirm the conflict, dismiss it, verify the note again, approve a replacement or retire it.
   Keep the review outcome and evidence references. Sync distributes the team’s decision.

A note can describe what the code does or explain what the team intends. Capture this distinction during review.
When code disagrees with an adopted rule or decision, report the discrepancy through that workflow.
Existing code can violate a rule. A note conflict cannot alter a rule or grant permission.

## Phase 3 · Reassess the affected guidance

New evidence snapshots watch scoped dependency files and approved rules and decisions.
Reviewers can attach tracker criteria, published checks and review dates. The next lookup withholds affected notes and shows why in the review view.
Tugboat uses current local observations and synced results. A tracker edit becomes visible when a new read records it.
Use [the evidence setup steps](team-repo-contract.md#watch-inputs-that-can-change) in the Sportio trial.

- Extend evidence references to dependency manifests, lockfiles, configuration, approved decisions, tracker criteria and relevant test results.
- Check inputs when Tugboat observes a change or when someone requests reassessment. Record which inputs it could check and when.
- Reuse [selective bootstrap reassessment](../src/tugboat/bootstrap_refresh.py) to focus review on affected modules. Reuse the existing note review and publication flow.
- Keep the active text of a corrected note separate from its prior versions. Evidence-enabled bootstrap proposals already preserve earlier versions in Git.
- Preserve the terms of a gradual migration. Verify which paths use the old approach, which use the new one and when each applies.
- Support an optional review date for guidance with external evidence that Tugboat cannot observe. Route overdue notes for review.

## Phase 4 · Review task history retention

The active task window remains six calendar months. Recent checkpoints preserve progress, claims and pending choices.
A saved result outside the active window appears stale. It cannot count as current evidence.
An unresolved question, decision or assumption can lose context when its records leave the active window.
Use historical review to find signed records, including older handovers. Verify outstanding decisions and record a fresh assessment before relying on them.

The team can keep published records at the branch tip longer or disable cleanup.
The [team retention policy](team-repo-contract.md#published-history-retention) defaults to six months.
Historical review uses the fetched branch and the approved signing keys.
Git retains the commit history after cleanup. A longer retention period changes branch storage and requires a team decision.

| Situation | Active task context | Historical review |
|---|---|---|
| An old claim is carried by a recent checkpoint | Ownership can still appear until a handover releases it. | Shows the original verified claim and any verified handover. |
| The checkpoint carries an old test result | The result appears stale and Tugboat asks for fresh evidence when needed. | Shows the verified original report where available. |
| A question or assumption loses its opening record | The remaining events cannot prove closure or approval. | Shows the older verified context on request. |
| Cleanup removes an old record from the branch tip | The old record stays outside the active window. | Shows the verified record if its commit is still available. |

## Acceptance cases for the Sportio trial

| Case | Expected result |
|---|---|
| Login code changes from three retries to zero | After the change, startup and note lookup withhold the prior title and text. The review view explains which evidence changed. |
| Unrelated app file changes | Verified notes with unchanged inputs remain eligible. |
| Local edit, branch switch or missing evidence file | The next lookup rechecks applicable evidence. It withholds a note when it cannot verify the input. |
| Old note has only a verification date | A maintainer can inspect it and verify it. Normal agent output withholds it in an enabled checkout. |
| Agent reports a conflict | The developer receives a report ID and sees the affected note’s status. A teammate sees the approved outcome after sync. |
| Legacy and new code coexist | The note describes where each approach applies. A scoped conflict leaves other verified guidance available. |
| A correction supersedes an old claim | Default lookup and session output offer only the verified replacement. Reviewers can trace the change. |
| A task resumes with an old checkpoint | Tugboat checks whether the saved result still applies and preserves unresolved work as required by the retention policy. |

Use the guide during development to collect real examples and missing requirements.
Keep the guide’s behaviour table tied to the tested release. Record proposed behaviour in this plan until tests confirm it.
