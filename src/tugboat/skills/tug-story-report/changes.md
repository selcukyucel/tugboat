# Changes to one story

Compare the current read against the last verified local values. Read all direct link pages.
Read the exact key, including after reassignment or closure. Run `tug stories changes SHOP-123` with the following structure.

```json
{"key":"SHOP-123","description":"Show the delivery fee.","assignees":["pat"],"priority":"High","status":"In Review",
 "links":[{"kind":"blocked-by","key":"SHOP-122","state":"open"}]}
```

Use visible description text or a Jira document. Use stable Jira account IDs or GitHub logins.
Supply an empty string for a verified empty description or priority. Supply an empty list for verified empty assignments or links.
Omit unreadable fields. Use the direct links and states from `tug-story-ready`. Omit partial link lists. For a complete list, use `unknown` for individual states you cannot verify.
For a failed story read, supply only the key and `"complete":false`.
Show the affected work when a watched dependency or description changes.
The command keeps local hashes. It cannot recover previous wording. Run the separate acceptance comparison when the daily loop requires it.
