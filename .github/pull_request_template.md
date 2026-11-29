<!-- Thanks! Two things matter here: -->

## What & why

<!-- One paragraph. If it fixes a silent failure, say what made it silent. -->

## Checks

- [ ] The title starts with `New:`, `Fixed:` or `Security:` when a user would notice the change (it is the changelog line, see CONTRIBUTING.md); otherwise no prefix
- [ ] One line for this change under `## Unreleased` in CHANGELOG.md (same prefix, PR number at the end)
- [ ] `python tests/run_all.py` is green (every suite runs on its own temp stores, so the app may keep running)
- [ ] Behaviour changes come with a test that would have caught the old behaviour
- [ ] No personal data, tokens or hardcoded local paths in the diff
- [ ] Based on current `main` (history was rewritten 2026-08 — rebase, don't merge old bases)
