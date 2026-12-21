# Field discovery

1. Run `tug profile show --read-only`.
2. Use the configured connection to read field metadata for one configured Jira project or GitHub issue repository.
3. Run `tug stories fields` with metadata on standard input.

```json
{"tracker":"jira","scope":"SHOP","complete":true,"fields":[
 {"id":"customfield_10042","name":"Acceptance Criteria"},
 {"id":"customfield_10020","name":"Team cycle","schema":"com.pyxis.greenhopper.jira:gh-sprint"},
 {"id":"customfield_10016","name":"Story point estimate"}]}
```

4. Show ambiguous names and missing fields. Use stable IDs to distinguish candidates.
5. Stop after reporting candidates. Discovery grants no authority to change configuration.

Read all field pages for this scope only. Skip issue searches, hook observations and unrelated diagnostics.

For GitHub, use `github-projects` and a configured `owner/repository` scope. Use project field IDs.
Use the custom field schema identifier when available. Send no issue values, credentials or other data.
Use `complete: false` for partial lists. Suggestions do not change the project profile.
