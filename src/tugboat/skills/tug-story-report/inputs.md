# Report inputs

For sprint and stand-up, use an IANA timezone such as `Europe/London`. The default is the checkout machine’s local time.
Read all pages, including completed stories. Keep at most 300 distinct keys. Set `complete` to false for incomplete coverage.
For Jira, use the exact query from the requested report command.
For GitHub, use full `owner/repo#number` keys. Exclude pull requests from issue searches.
Provide the tracker name `jira` or `github-projects`. Include each key, status, direct links and optional title.
Use `links: null` for unavailable or partial dependencies. Set `blocked` to true for explicit tracker blocks.
Use Jira's status category to supply `category` as `todo`, `in-progress` or `done`. Leave unknown categories null.
For GitHub use the issue state as status. Use the project column for the optional phase.
Use a verified team mapping for custom names. Allowed phases are `backlog`, `ready`, `development`, `review`, `qa`, `blocked`, `done` and `unknown`.
Never infer completion from a label, a column or a merged pull request.
