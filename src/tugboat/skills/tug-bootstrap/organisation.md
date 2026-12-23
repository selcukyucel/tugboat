# Organisation layer

Organisation guidance has its own repository and applies across teams.

## New layer

1. Ask for an empty folder or fresh clone.
2. Run `tug layer new organisation FOLDER --id ID --preview`.
3. After the user agrees, repeat with `--yes` instead of `--preview`.
4. The user commits, pushes and obtains approval before an application connects.

Ask who owns each standard. Leave a standard without an owner out of the files.

## From existing standards

Use this when the user has applications or documents that already show how teams work.

1. Ask which applications and documents to include. Never add a source the user did not name.
2. Ask who owns each decision: architecture, technology, AI use and tools, security, privacy, obligations, review and ownership.
3. Ask which document records each decision. A shared practice is not a decision.
4. Write the private `tug.organisation-bootstrap/1` input file outside the checkouts.
5. Ask the maintainer to run `tug bootstrap organisation FILE` in Terminal and to confirm the preview.
6. Help read the assessment: confirmed standards, observed patterns, exceptions, conflicts and missing decisions.
7. Explain the impact on applications before the maintainer submits a proposal.

The maintainer runs every `tug bootstrap` command. Never run one, submit, merge or edit a trust file.
Never state that a decision is approved. Only the merged authority file and a review in GitHub do that.
The authority proposal comes first. Then run the assessment again.
