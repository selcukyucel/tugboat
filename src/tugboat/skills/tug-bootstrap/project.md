# Project layer

Use this procedure only for an explicit Project request under the confirmed authoring plan.
Keep guide-only requests private. Never open a Team proposal here.

## Prepare the installation

1. Check the plan for an existing Project. Skip creation when it exists.
2. For a new Project, preview `tug layer new project --id NAME --preview`.
3. After approval, replace `--preview` with `--yes`.
4. Have the maintainer preview `tug init --layered --preview` in Terminal.
5. For offline notes without a remote, include `--repo OWNER/NAME` with the confirmed application identity.
6. Have the maintainer install the approved configuration with `--yes` in place of `--preview`.

For an existing traditional Team installation, review `tug init --migrate --preview` before creating a Project.
Stop after setup for templates alone.

## Assess application code

1. Require the SKILL.md access check for this host, model and servers before reading source.
2. Follow [discovery](discovery.md) within the approved scope. Use `tug context PATH --manifest` for installed layered guidance.
3. Trace build, lint and test commands to their definitions. Never execute discovered scripts.
4. List detected commands separately from completed checks. Mark untested commands and conflicting variants unresolved.
5. Describe architecture, dependencies, module boundaries, conventions, success and failure paths, exceptions and sensitive areas.
6. Cite source paths and counterexamples. Separate legacy patterns from recommended changes.
7. Show proposed Project changes and their effects. Ask which items to keep, edit, defer or decline.

Send protection requests to separate protected-path, AI tool, signer or decision-authority review.
Never infer adoption, tool approval or hook trust from a finding.

## Preview selected findings

1. Save reviewed summaries outside the checkout in a private `tug.findings/1` JSON file. Exclude raw scans and transcripts.
2. Use a `findings` array with one object per proposal.
3. Include `key` (lowercase slug), `title`, `observation`, `evidence`, `target` and a single entry in `forms`.
4. For each evidence object, include `kind` (code, test or document), `path`, full commit `revision` and file `sha256`.
5. Use `git show COMMIT:PATH | shasum -a 256` for the digest of a verified file.
6. Put exceptions in `contrary`. Write only approved guidance in `content`. Keep observations separate.

| Form | Example target | Additional fields or effect |
|---|---|---|
| command | command:test | Use `command` with argument strings, such as `["make","test"]`. Cite a standalone command line. |
| behaviour or practice | knowledge:cart | Include `owner` and `paths`, such as `["Cart/**"]`. |
| procedure | skill:add-screen | Give repeatable steps in `content`. Use `paths` for the applicable modules. Otherwise, only cited paths match. |
| constraint | rule:GEN-001 | Confirmation adopts an advisory rule. Obtain explicit agreement. |
| choice | decision:DEC-0001 | Include Context, Options, Choice and Reason as level-two headings. The decision stays proposed. |
| role | agent:cart-reader | List only approved read-only `tools` from Read, Grep and Glob. |

The CLI checks tools on PATH and checks local scripts against committed executable files.
A competing command for the same step needs resolution even if you select only one candidate.
Path guidance lists matching skills without loading their instructions. Use `tug context --intent add-screen` for explicit selection.

1. Run `tug layer project --findings FILE --select KEY --preview`. Repeat `--select` for each approved key.
2. Show the exact Project and lock diff, inherited constraints and local installation changes.
3. For edits, change the private draft and preview again. For cancellation or refused lock changes, stop without applying.
4. Give the maintainer the complete Terminal command with `--confirm-lock DIGEST` replacing `--preview`. Never run confirmation yourself.
5. After installation, inspect `tug explain --path PATH` and `tug context PATH --manifest`.
6. Repeat the preview to check for an empty diff. Leave Git operations to the maintainer.
