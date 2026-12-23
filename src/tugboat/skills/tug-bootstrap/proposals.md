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
5. For each candidate, answer these questions separately before you list it:
   - Type: knowledge, decision, rule, requirement, command, agent or skill. A choice in code without a recorded agreement is knowledge, not a decision.
   - Layer: Core if Tugboat already provides it, Project for one application, Team for related applications, Organisation for a documented company obligation. Never propose a change to Core.
   - Closest resource: check inherited, pending, superseded and declined items by ID, then by content. Offer reuse, extend, update, keep separate or ask an owner. A similar name is only a lead.
   - Doubt: name contrary evidence, or say what makes the type or layer ambiguous. A repeated practice never makes a rule mandatory.
   Protected paths, signers and tool access keep their separate reviews. Never offer them as notes or rules.
   If two sources conflict, name both and hold only the candidates that depend on them.
6. List at most ten notes and three rules in chat. Give each note a title and its paths. Give each rule its proposed wording and its evidence. Add the type, layer, owner to ask and one short reason for each. A missing layer defers the candidate. Never create a repository for it.
7. Ask which ones to share. Accept none as an answer.
8. For each chosen note, follow `tug-capture-notes`. Write the draft from the guide's verified text, check it against the code again, and let the developer accept, edit or drop it.
9. For each chosen rule, follow `tug-suggest-rule`.
10. If there are no candidates, or the developer declines, say so and stop.
