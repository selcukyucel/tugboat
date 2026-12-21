# Sprint progress

Apply [inputs.md](inputs.md) to the current tracker snapshot.

1. For Jira, run `tug stories jql --report sprint`.
2. For GitHub, read assigned issues and their current project iterations.
3. Run `tug stories sprint`. Add `--sprint "Sprint 13"` for a specific active sprint or iteration.

```json
{"tracker":"jira","user":"pat","board":"Mobile","timezone":"Europe/London","complete":true,"capacity":8,"end":"2026-12-14","stories":[
 {"key":"SHOP-123","assignees":["pat"],"status":"In Review","category":"in-progress","links":[],"points":3,"due":"2026-12-13",
  "sprints":[{"name":"Sprint 13","state":"active"}]}]}
```

Supply one verified board or project ID in `board`. Separate boards even when sprint names match.
If the board is unknown, omit the budget and sprint end. Keep verified issue deadlines.
Use the signed-in account for `user`. Supply only verified iteration states. Leave unavailable states null.

## Workload and deadline risks

1. Read the confirmed story point field for each issue. Use `tug stories fields` for unfamiliar field names.
2. Supply numeric `points` including verified zeroes. Leave missing estimates null. Never convert time or T-shirt sizes to points.
3. Supply the confirmed personal budget for the entire selected sprint as `capacity`. Omit it when unknown.
4. Supply the sprint's local end date as `end` and each verified issue deadline as `due`. Use YYYY-MM-DD.
5. Select one active sprint for capacity and deadline checks. Never combine budgets across boards.
6. Add `--date YYYY-MM-DD` only for a requested assessment date. The default is today.
7. Report blocked work, excess points and deadline warnings separately. Explain missing estimates and unverified scope.

Unallocated capacity excludes all assigned points. Capacity after completed work excludes only completed points.
An unfinished issue within two calendar days of a deadline triggers an advisory warning. This does not predict completion.
