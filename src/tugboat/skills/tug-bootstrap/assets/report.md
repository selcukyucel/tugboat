# Developer guide for [project or module]

**Local draft · [complete or partial] · [date]**

Record the repository, commit, scope, team guidance revision and exclusions.
Use repository-relative `path:line` references with symbol names throughout. Label inferences and unknowns.
Replace the prompts below. Omit fields that do not apply.

## Start here

What does this project do? Which file should a new developer open first, and why?
Identify the stack, version constraints, build tools and test runners from manifests and CI.
Give the documented build, test and style commands with their working directories. Mark unexecuted commands as untested.

## Architecture

Describe the system boundaries, entry points and ownership of state.
Show dependency direction. Explain how code selects implementations at runtime.

| Module or target | Responsibility and interface | Depends on | Implementation and test evidence | Coverage and gaps |
|---|---|---|---|---|
| [path] | [role and public symbol] | [targets] | [references] | [reviewed, partial or excluded, with reason] |

### How [real feature] works

Follow an input through named functions to the output. Include data transformations and side effects.
Show where a failure starts, who handles it and what the caller or user sees.
Identify the test that checks this behaviour or record the missing check.

### How to change [concrete behaviour]

Give the smallest sequence of edits, registrations and checks using an existing implementation as the example.
Explain which change stays local and which change crosses modules. Cite the dependency that causes extra work.

## Coding style and patterns

| Concern | Practice and scope | Evidence | Exceptions or alternatives | Authority |
|---|---|---|---|---|
| [naming, layout, formatting, tests, etc.] | [specific practice and paths] | [examples] | [where it differs] | [tool setting, team rule with mode, decision or observation] |

### Pattern — [descriptive name]

Repeat for each significant pattern. Link related patterns and risks where relevant.

- **Use and limits.** What problem does it solve? Where does a different approach apply?
- **Worked example.** Walk through real types and calls in order. Cite a second use for a recurring pattern.
- **Common mistake.** Explain the consequence and the alternative used in the project.
- **Checks.** Name a relevant test and its assertion. Include any demonstrated performance or concurrency constraint.

## Risks and checks

### Risk — [specific failure condition]

Repeat for each supported risk. Distinguish a possible failure from a documented incident.

- **Trigger and symptom.** Identify the affected paths, caller and observable impact.
- **Cause and evidence.** Show why the code permits the failure and what makes it easy to miss.
- **Safer approach.** Cite the applicable pattern or label the remedy as a proposal.
- **Verification.** Give a reproducible check and expected result. Distinguish passed, failed, blocked and untested checks.

## Decisions and gaps

List conflicting examples, relevant decisions, possible migrations and unresolved questions.
For each open choice, explain which future change depends on the answer.
Record any unreviewed modules, unavailable tests and the next place to resume.
