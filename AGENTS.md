# Tests during development

The full suite is slow. Do not run it for every task or after every edit.
Run only the test modules that cover what you changed. `src/tugboat/layers.py` is covered by `tests/test_layers.py`.
Use `uv run python -m unittest discover -s tests -p test_layers.py`. Search `tests/` for the module name to find other tests that use it.
For a small fix, run the single affected test class or method.
For changes to documentation, comments or wording, run no tests unless a test reads that file.
Run the full suite only when the user asks, or once at the end of a change to code that many modules share.
Do not run it before a release: `tools/release.py` already runs it.
Do not repeat a passing run when nothing has changed since. After a failure, rerun only the failed tests.
In your summary, name the tests you ran and say whether the full suite ran.

# Release checks

Use the release procedure in the README. Run only offline tests for releases.
Do not launch VS Code or other installed coding hosts for release verification.
Do not enable optional host tests or run them separately to clear skips.

# GitHub

Use the `gh` CLI and `git push` normally: commit, push, open pull requests, and read or update issues.
