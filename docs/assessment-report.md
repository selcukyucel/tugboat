# Review findings on one page

`tug bootstrap report` writes one HTML file with every finding, its evidence and the recommended destination.
It works offline, uses no model and changes no repository or permission.

## Create the page

1. Complete a [Bootstrap scan](bootstrap.md), prepare a [findings file](finding-routes.md#classify-findings-from-documents), or both.
2. Run `tug bootstrap report RUN --findings ../findings.json`. Omit the part that you do not use.
3. Open the printed file in a browser.

The page is private to your account under `TUG_HOME/bootstrap/`. Use `--output FILE` to choose a place outside the checkout.
Use `--json` to print the same data as `tug.assessment/1` and write nothing.
The page loads nothing from the network. With script off, it shows the assessment as text.

The data holds no source code. It can hold private guidance and proposed text, so treat the file as private.
It replaces the folders of your machine with placeholders.

## Read the counts

`discovered` is the sum of four groups. Each finding belongs to one.

| Count | Findings |
| --- | --- |
| `covered` | Guidance in effect already provides it |
| `duplicate` | Another finding proposes the same value |
| `blocked` | It has a conflict or depends on a blocked finding |
| `proposed` | Every other finding |
| `undecided` | The `blocked` and `proposed` findings without accept, decline or defer |

Press a count to list its finding IDs. A link to a hidden finding clears the filters. The filters change the counts. Pressing a count does not.
The coverage banner says what the assessment did not read.

## Make choices

1. Filter by layer, owner, repository, type, status or decision. Press `/` to search.
2. Open a finding to compare the current and proposed text.
3. Choose accept, decline, defer or investigate, and give a rationale.
4. Correct the type, layer, owner or destination if needed.
5. Press **Download choices**.

To decide several at once, select findings and use **Apply to selected**. It changes only selected findings that are shown.
It accepts only findings with status `ready`.

The browser keeps unfinished choices for this assessment. **Forget page choices** removes them.
**Resume from exported choices** loads a downloaded file.
Browsers can share this storage between local pages. Forget the choices on a shared account.

You can edit proposed text for a knowledge note, decision, rule, skill or agent from a findings file.
Change commands, requirements and tools in the findings file.

The **Shareable summary** holds counts, IDs, titles and states. It holds no evidence, owners or proposed text.
A title that holds a path, a web address or a secret shows as `[redacted]`.
Read the other titles before you share it.

## Save the choices

1. Run `tug bootstrap apply-review RUN --findings ../findings.json --review tugboat-review.json`, with the same inputs as the report.
2. Check each change, edited text and refused choice.
3. To save, repeat the command with the printed `--confirm DIGEST`.

The CLI checks every choice again. It refuses an unknown ID, a changed finding, an unsafe destination or an added field.
It saves the other choices and exits with code 1. A changed file refuses only the findings that depend on it.
A file for another application is refused as a whole.

Choices stay private, as with [`classify`](finding-routes.md). They grant no approval and publish nothing.
Edited text goes into your findings file, which must be outside the checkout.
A correction or edit also updates an exported [private proposal](proposals.md) and removes its approval.
The preview names each proposal that will change and each approval that will be removed.
A change to one of those proposals after the preview needs a new preview.

## Apply Project guidance

After saving, run the printed `tug layer project` preview with your findings file.
It shows the exact Project and lock difference and needs its own confirmation.
The page shows only which lock entries a choice could add or change.

## Check the behaviour offline

Run `PYTHONPATH=src:tests uv run python -m unittest test_assessment` from the Tugboat repository.
The tests of the page's counts and export need Node.js.
