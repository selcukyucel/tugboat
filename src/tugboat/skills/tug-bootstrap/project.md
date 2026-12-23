# Project layer

Project guidance stays inside one application repository.

1. Run `tug layer new project --id NAME --preview`.
2. After the user agrees, repeat with `--yes` instead of `--preview`.
3. Add only selected items under `.tugboat/project/`. Each folder README explains its format.
4. Preview with `tug init --layered --preview`. The user installs and commits.

An application with an existing Team installation must migrate first: `tug init --migrate --preview`.
