# Tracker diagnostics

1. Run `tug profile show --read-only`.
2. Verify the signed-in account through the configured tracker connection.
3. Read at most one issue per configured project or repository. For unrestricted Jira, test only the relevant projects.
4. Test a read-only issue search in each scope. For Jira, run `tug stories jql --project SHOP` with the configured project key. Use its exact query.
5. Use [fields.md](fields.md) for each accessible scope. Reuse the same metadata for the diagnostics.
6. Run `tug doctor tracker` with the results on standard input.

```json
{"tracker":"jira","connection":"ok","scopes":[
 {"scope":"SHOP","access":"ok","search":"ok","fields_access":"ok","complete":true,
  "fields":[{"id":"customfield_10042","name":"Acceptance Criteria"}]}]}
```

7. Report failures and unverified checks separately. Show the suggested remedies.

Use `ok` only for a successful operation, `denied` for an explicit permission denial, `failed` for other errors and `unknown` for untested access.
An empty search can verify the search operation. It cannot establish issue access.
Omit `fields` and `complete` when field access is unavailable. Supply an empty scope list if the connection fails.
Use only the configured connections. Never request more permissions, post a comment or modify an issue to test access.
