# Team proposals

Require an explicit request after guide delivery. Recheck host approval, revision, scope and guidance.
Draft nothing for the team before the developer answers.

1. Choose note candidates from the guide. Each must meet all of these conditions:
   - You read it in the code at the recorded commit. Exclude sampled modules, inferences and untested claims.
   - It applies to a few paths, and a developer working on those paths needs it.
   - No note found by `tug notes` already says it.
2. Choose rule candidates separately. A rule candidate is a practice that the code or its tests already keep, or a trap that a rule could prevent, with no team rule covering it.
   A difference from an existing rule or decision is not a rule candidate. List it as an open choice for the team.
3. Leave out security weaknesses, personal data and the locations of keys or tokens. Suggest a private ticket for them.
4. Run `git merge-base --is-ancestor COMMIT origin/HEAD`, substituting the recorded commit. If it fails or cannot run, say that the guide may come from a branch the team does not use. A note must hold for the code the team works on.
5. List at most ten notes and three rules in chat. Give each note a title and its paths. Give each rule its proposed wording and its evidence.
6. Ask which ones to share. Accept none as an answer.
7. For each chosen note, follow `tug-capture-notes`. Write the draft from the guide's verified text, check it against the code again, and let the developer accept, edit or drop it.
8. For each chosen rule, follow `tug-suggest-rule`.
9. If there are no candidates, or the developer declines, say so and stop.
