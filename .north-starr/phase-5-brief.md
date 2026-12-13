# Shared codebase analysis · Evidence for Phase 5

The project owner requested the shared codebase analysis architecture on 13 December 2026.
The original request described one initial analysis, team guidance and an additional timestamp for each deliberate repeat.
The owner also requested that bootstrap recognise different implementations of one use case during gradual migrations.
The analysis should identify earlier and newer approaches where evidence permits and adapt the generated guidance.
The [onboarding plan](../docs/onboarding-plan.md#phase-5--shared-codebase-analysis) records the proposed split between phases.

## Reference design

The original [North Starr bootstrap skill](https://github.com/selcukyucel/north-starr/blob/main/skills/bootstrap/SKILL.md) was retrieved on 13 December 2026.
Git blob `c4cbfb12b41f229ef846a728813265cb51796fe5` has SHA-256 `1a22a30886306ff971bdb3c8b19a0d4b674177eaca934bd28601fde95e8af473`.
Steps 1–4b cover module boundaries, recurring patterns, risks, evidence and review. Step 5 writes tool configuration.
Tugboat can use the discovery method while keeping shared notes and policies subject to team review.

## Compatibility observations

The [offline probes](check_examples.py) use a synthetic Git tree and the Tugboat 0.73.0 validators.
A tree read excluded edits and untracked files. The tree distinguished a symbolic link from a regular file.
A simulated reviewed note passed team checks and matched one app and path.
An extra header field, duplicate JSON key and four-turn transcript failed validation.
A separate three-turn transcript passed the existing check. Short excerpts still require screening and human review.

The [decision format](../src/tugboat/starter/decisions/README.md) records scope and status. Only accepted decisions apply.
The [rule format](../src/tugboat/starter/policies/README.md) separates advisory and required rules. Only adopted rules apply.
A path alone cannot distinguish a new feature from a fix in the same file. A reviewed note can describe both cases.

The probes use [Git tree listings](https://git-scm.com/docs/git-ls-tree), [Git object reads](https://git-scm.com/docs/git-cat-file)
and [Python subprocesses](https://docs.python.org/3.11/library/subprocess.html). They use no model or live app.
