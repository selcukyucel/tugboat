---
name: tug-visual-record
description: Maintain an opted-in Tugboat task's HTML record during planning, implementation, verification and human review.
---

Start a record when the user asks for a visual development record for the task.

`tug visual start --note "Describe the requested outcome and why it matters."`

Update the same record before work, after meaningful changes, and after verification or human review.
Use `tug visual update --stage planned --note "Describe the expected behaviour and an example."`
Other stages are `in-progress`, `implemented`, `verified`, `reviewed` and `completed`.
Use `--key` when several tasks are held. Use the same key throughout.

Tugboat records the author, timestamp and commit. Repeat `--evidence REPORT_ID` to cite current task reports.
Treat every stage as reported progress. Use `reviewed` only for an actual human review.
Keep observed verification separate. Read the automatic audit history with `tug task report KEY`.
Never copy the audit history into an export.

Use short notes that a developer, product reviewer, QA tester or manager can read without the chat.
Record passed, failed and untested cases separately. Record human review only after it occurs.
Leave credentials, private conversations and raw logs out of notes.
A visual entry does not change task status or count as approval or verification.

Use `tug visual open` for local review. Export only the requested stages for sharing.
