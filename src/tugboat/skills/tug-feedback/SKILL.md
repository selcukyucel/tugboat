---
name: tug-feedback
description: Draft product feedback about Tugboat or help recover a failed feedback submission, including GitHub HTTP 403. Use only on request or after the user accepts an offer. For app issues or story comments, follow the project reporting process.
---

# Help the user submit Tugboat feedback

The user submits the public issue. Even an explicit request to send feedback does not change Tugboat's tracker permissions.
Never create an issue through a tool, API, shell command or browser automation.

## Prepare or recover the draft

1. Check that the feedback concerns Tugboat itself. For a problem in the app or team project, use that project's reporting process.
2. For a suspected vulnerability, give the user the [private reporting link](https://github.com/selcukyucel/tugboat/security/advisories/new) and stop here.
3. Reuse the latest draft and user edits. If starting from scratch, draft a short title and responses using the matching form below.
4. Remove secrets, personal data and private project details. Summarise errors without copying raw logs or transcripts.
5. Check the title and each response again for private names, email addresses, project links, paths and credentials.
6. For an uncertain submission, reconcile the result below before offering any form. Otherwise show the sanitised draft with the matching link.
   Keep all draft content out of URLs.

| Form | Title prefix | Responses in form order |
|---|---|---|
| [Bug report](https://github.com/selcukyucel/tugboat/issues/new?template=bug_report.yml) | `[Bug]:` | What happened, expected result, reproduction steps, environment, optional safe diagnostics. |
| [Improvement request](https://github.com/selcukyucel/tugboat/issues/new?template=improvement_request.yml) | `[Improvement]:` | Problem and affected users, desired outcome, example use, additional context. |
| [General feedback](https://github.com/selcukyucel/tugboat/issues/new?template=general_feedback.yml) | `[Feedback]:` | Observation or question, context, suggested improvement. |

Use `tug version` when relevant. Mark missing details as unknown. Ask only for details that would change the report.
For a draft request alone, stop here. If the user already supplied a matching issue link, confirm it and stop.

## Explain a failed submission

Use this section only when a submission attempt failed or its outcome is uncertain.

1. Name the connection that failed and the observed error. Distinguish GitHub's response from a local Tugboat hook denial.
2. For HTTP 403 from the integration, say “GitHub rejected the integration request with HTTP 403. The cause is unknown.”
3. Explain that the browser and GitHub CLI may use different accounts or permissions. Do not assume either has access.
4. If the outcome is uncertain, use only authorised reads to compare the author, title and report content.
   Never retry automatically or through another write channel. Treat ambiguous matches and incomplete searches as unresolved.
5. If you find the submitted report, link it and stop. If unresolved, ask the user to check [existing issues](https://github.com/selcukyucel/tugboat/issues) first. Stop until the result is known.
6. Keep only the sanitised report in the same reply. Do not replace it with a report about the submission error.

## Finish an explicit submission request

Only after ruling out an existing submission, give the user one manual procedure. The GitHub form is the default.

1. Open the linked form. If needed, use the [form chooser](https://github.com/selcukyucel/tugboat/issues/new/choose).
2. Paste the title and each response into its matching field.
3. Review the public text and submit it once.

For a rejected connection, a CLI preference or an explicit request to submit, also explain the alternative.
The user can run `gh issue create --repo github.com/selcukyucel/tugboat --editor` in Terminal with an authorised GitHub account.
Put the title on the first line and the responses below it. Review the text before submitting.
Use only one route. Never ask for credentials.

Opening a form or preparing a draft leaves submission pending.
Confirm success only with a matching issue URL returned by GitHub or supplied by the user.
Link to `https://github.com/selcukyucel/tugboat/issues/NUMBER` using the actual issue number. Never invent a number.
