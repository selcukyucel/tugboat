# Release readiness

Apply [inputs.md](inputs.md) to the current tracker snapshot.

1. For Jira, run `tug stories jql --report release --fix-version "3.2"` with the requested version.
2. For GitHub, read all issues for that milestone in each configured repository.
3. Include every assignee and unassigned work.
4. Check the linked candidate commit and current review decision through the GitHub connection.
5. Read actual QA results for the candidate where available.
6. Run `tug stories release "3.2"` with the requested version.

```json
{"tracker":"jira","complete":true,"stories":[
 {"key":"SHOP-123","status":"Delivered","category":"done","links":[],"assignees":[],"fix_versions":["3.2"],
  "repos":["acme/shop-ios"],"evidence":[{"repo":"acme/shop-ios","commit":"0123456789abcdef0123456789abcdef01234567",
  "review":"pending","approved_commit":null,"checks_commit":null,"checks":null,"qa_commit":null,"qa":"untested"}]}]}
```

For GitHub, replace `fix_versions` with `"milestone":"3.2"`. List affected repositories in `repos` using the story and its linked work.
Use all assignee IDs or logins. Use [] for confirmed unassigned work. Omit inaccessible assignments.
Use `review` for the current decision (approved, changes-requested, pending or dismissed).
Reconcile all check runs and statuses as in tug-pr-status, without recording. Set `checks_commit` to the observed head.
Use `checks` of passed, failed, blocked or untested. Only all successful current attempts can pass.
Recheck the candidate after collecting evidence. Discard evidence if the head changed. Report inaccessible sources.
If the latest local PR conflicts with the supplied evidence, report readiness as unverified.
Recommend a separate `tug-pr-status` refresh for that task. Never overwrite local evidence during a release check.
Include each repository once in `evidence`. Use a null commit for missing candidates.
Use full commit IDs. Include `approved_commit` only for verified approval of that exact revision.
Include `qa_commit` and `qa` for a verified result of `passed`, `failed`, `blocked` or `untested`.
A QA pack documents a handoff. It cannot establish a passing result.
Use null for missing evidence. Set `complete` to false if repository coverage or candidate selection is uncertain.
The report cannot approve a release.
