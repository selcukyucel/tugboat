# Keep guidance useful

Use this when the user asks what guidance is missing or stale, what a change affects,
how to review many findings or how to share one resource between applications.

| Question | The maintainer runs in Terminal |
| --- | --- |
| What is missing or stale? | `tug bootstrap gaps` |
| What does a change affect? | `tug bootstrap refresh` |
| Which of these findings should we keep? | `tug bootstrap report RUN`, then `tug bootstrap apply-review` |
| Can these applications share one resource? | `tug bootstrap promote FILE` |

1. Name the one command that answers the question and explain what it reads.
2. The maintainer runs it. Never run a `tug bootstrap` command or read its private runs.
3. Help read the output the user shows. Separate confirmed gaps from what was not assessed.
4. Change no layer, lock or trust file. Each owner reviews their own change.

A suggestion, an approved draft, a merged change and an installed revision are different states. Never merge them.
