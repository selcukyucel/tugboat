# Daily stand-up

Apply [inputs.md](inputs.md) to the current tracker snapshot.

1. For Jira, run `tug stories jql --report standup`.
2. For GitHub, include assigned open issues and issues closed since yesterday.
3. Read yesterday's activity for each issue, including the actor and time with timezone.
4. Run `tug stories standup` in the app checkout.

Supply `tracker`, `user` (signed-in account ID or login), `board`, `timezone`, `complete` and `stories`.
Include each story's assignees. Separate boards. Use yesterday from midnight inclusive to today's midnight exclusive.
Read all activity pages. Omit incomplete activity and set `complete` to false. Include `activity` on each issue, for example `[{"actor":"pat","at":"2026-12-10T14:30:00Z","action":"updated"}]`.
Allowed actions are `started`, `updated`, `commented`, `reviewed`, `completed` and `reopened`. Omit unavailable activity.
The command checks yesterday's commits on the current branch. Present today's plan as suggestions.
