## What and why

<!-- One paragraph. If it fixes a silent failure, say what made it silent. -->

## Changelog

<!-- One line for CHANGELOG.md, written there on merge with the PR number
     (do not edit CHANGELOG.md here). "**Fixed:** what a user notices", or
     "**New:**" / "**Security:**"; plain text for internals. Left empty,
     the title is the line. -->

## AI help

<!-- None, or which tool and what for (wrote the code, the tests, only a review). See CONTRIBUTING.md#ai-help. -->

## Checks

- [ ] The title starts with `New:`, `Fixed:` or `Security:` when a user would notice the change (see CONTRIBUTING.md); otherwise no prefix
- [ ] The `## Changelog` section above holds this change's line (same prefix); CHANGELOG.md itself is not edited
- [ ] `python tests/run_all.py` is green (every suite runs on its own temp stores, so the app can keep running)
- [ ] A behaviour change comes with a test that would have caught the old behaviour
- [ ] New UI text is in `frontend/i18n/en.json` and `de.json`; public text uses they/them
- [ ] No personal data, tokens, titles from your library or local paths in the diff (fixtures are made up)
- [ ] Based on current `main` (history was rewritten in 2026-08, so a branch from before that needs a rebase)
