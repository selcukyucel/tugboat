# Prompt for g34 Piper

Use this in a g34 Piper development session.

---

Evaluate what g34 Piper can adopt from Tugboat’s knowledge integrity work. Start with a short audit of Piper’s current behaviour. Then implement the smallest useful change that fits Piper’s existing workflow. Preserve work already in progress.

## Why this matters

An agent can follow every governance rule and still produce a wrong implementation if it learns from stale guidance. In a test iOS project, login retries changed from three to zero. Tugboat 0.76.0 still offered the old note after a successful sync. The team copy was current, but the claim no longer matched its evidence.

## What Tugboat implemented

1. **Check the evidence before offering a note.** The team opts in per app. A review binds an exact note version to an app commit and source files. Lookup compares committed and local files. It withholds unsupported notes from normal delivery. Capture and bootstrap can include the evidence in the note proposal.
2. **Record and review a conflict.** The agent or developer records a suspected contradiction against a note version and a committed file. A report ID confirms that Tugboat saved it. The affected checkout withholds the note. A developer can submit a pull request for team confirmation or dismissal. After sync, the team’s decision applies where the evidence applies.
3. **Reassess the affected guidance.** New evidence entries watch scoped dependency manifests, lockfiles and applicable team guidance. Reviewers can also watch acceptance criteria, published checks or a review date. Checks use available local observations and synced evidence. A changed input triggers review for the affected note. People still judge whether its claim is true.
4. **Separate task history from active evidence.** Active task context has a six-month window. Old checkpoint results become stale even when the checkpoint remains recent. The team can keep published files on the branch tip for longer. A separate command reads verified history, including files removed from the tip when Git still holds their commits.

These changes passed automated tests in Tugboat’s development checkout. The live team trial and release are still pending. Semantic conflict detection and automatic owner notifications remain open.

## Where to look in Piper

- Start with the team repository sync, generated guidance and session-start adapters. Check which titles, text and paths reach an agent through each supported host.
- Inspect `src/g34_piper/memory.py`, especially retrieval, supersession and query receipts. Review work-item resume, compaction and the inputs to verification and approval.
- Check `g34 team propose --from-memory`, the approved memory workflow and the contract version 2 task records. Work items with tracker `none` still need to work.
- Check where Piper already validates evidence before reuse. Reuse existing approval, sensitivity and signing controls where they fit.

If you can access the Tugboat checkout, use `docs/knowledge-integrity-plan.md` and `docs/team-repo-contract.md` as references. The relevant modules are `note_evidence.py`, `note_watches.py`, `note_conflicts.py` and `recordhistory.py` under `src/tugboat/`.

## Implementation request

1. Reproduce one stale-guidance case through Piper’s normal entry point. Identify which inputs Piper can verify and which need a human review.
2. Start with approved team notes if they still enter context without an eligibility check. If Piper already covers that path, choose the next proven gap in memory retrieval or session recovery.
3. Use one eligibility decision for all affected delivery paths. Check again before showing note text. Cover generated guidance, sync summaries and resumed context as applicable.
4. Keep team notes, local memory and historical records within their existing access boundaries. Approval of content records who reviewed it. Evidence determines when it still applies.
5. Check contract version 2 interoperability before adding a schema or migrating a team. Define how older Piper and Tugboat clients behave when they encounter the new policy.
6. Preserve gradual migrations. A legacy approach can remain valid for maintenance while a newer approach applies to new work.
7. Use a disposable repository to test the change. Record which checks passed, failed or remain untested.

Use these cases to guide the tests. A note becomes unavailable after a relevant file edit and remains available after an unrelated edit. A stale title stays out of normal startup context. A conflict affects teammates only after the approved sharing step. An old checkpoint cannot revive stale evidence. A private memory item stays within its authorised scope.

Keep a local HTML section for developer and teammate review. Record what was planned, what now works, why it matters, the evidence and the remaining gaps. Update that section when an implementation or test changes its status. Keep development, release and trial status visible. Use a blank or sanitised example when the real case contains private information.

Finish with the changed behaviour, the tests and the next gap. Keep the work local until I authorise publication.
