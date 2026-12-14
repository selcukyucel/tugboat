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

Use short notes that a developer, product reviewer, QA tester or manager can read without the chat.
Record passed, failed and untested cases separately. Record human review only after it occurs.
Leave credentials, private conversations and raw logs out of notes.
A visual entry does not change task status or count as approval or verification.

Use `tug visual open` for local review. Export only the requested stages for sharing.
