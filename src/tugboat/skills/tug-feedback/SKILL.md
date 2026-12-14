---
name: tug-feedback
description: Draft a bug report, improvement request, or general feedback about Tugboat when the user asks to report it or accepts an offer to draft it.
---

# Draft feedback for Tugboat

1. Check that the feedback concerns Tugboat itself. For a problem in the app or team project, use that project's reporting process.
2. For a suspected vulnerability, give the user the [private reporting link](https://github.com/selcukyucel/tugboat/security/advisories/new) and stop here.
3. Draft a short title and the form responses from the facts the user shared. Ask only for missing details that would change the report.
   - **Bug report**. Include what happened, the expected result, the smallest known reproduction steps, and the environment. Use `tug version` if the installed version matters and is available. Mark missing details as unknown.
   - **Improvement request**. Include who has the problem, when it occurs, and what result would help.
   - **General feedback**. Include the observation or question and the context needed to understand it.
4. Remove secrets, personal data, and private project details from the draft. Summarise relevant errors without copying raw logs or transcripts.
5. Show the draft in chat with the [Tugboat issue chooser](https://github.com/selcukyucel/tugboat/issues/new/choose). Tell the user which form to select and where to paste the draft. The user reviews and submits the issue in GitHub.

Use only fixed GitHub links. Keep draft text out of URLs, and do not create an issue through an API or CLI.
