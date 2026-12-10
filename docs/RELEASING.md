# Releasing a version

How I cut a release, written down so I don't forget a step and so anyone
can see what a version number means.

**Contents:** [Two image tracks](#two-image-tracks) ·
[What changed, as the app shows it](#what-changed-as-the-app-shows-it) ·
[The version](#the-version) ·
[Steps](#steps)

## Two image tracks

- **`:main`** (and `:sha-<commit>`) is built on every push to `main`, so
  on every merge. It's for anyone who wants
  changes first.
- **`:latest`** and **`:X.Y.Z`** are a **release**. `:X.Y.Z` never moves,
  it's what the TrueNAS catalog app pins (`deploy/truenas/catalog/`).
  `:latest` moves with each release, so whoever pulls `:latest` only gets
  what I released on purpose, never a merge in between.

Each image knows its track (`CURATARR_BUILD_TRACK`). "Update available"
under the sidebar offers a `:latest` install the next release and a `:main`
install the next merge, each with the tag to pull.

A `:main` build has a number too: the release it follows plus the commits
since, like `1.3.0+47` (what `git describe` says). A release is just
`1.3.0`. The sidebar and the update dialog show it on both sides, so two
builds of main can be told apart at a glance. Sonarr's develop builds count
up the same way.

> *TL;DR: `:main` gets every merge, `:latest` only releases, `:X.Y.Z`
> never changes. A main build reads `1.3.0+47`.*

## What changed, as the app shows it

Like Sonarr and Radarr, the list gets written while merging, not at release
time. A pull request titled `New: …`, `Fixed: …` or `Security: …` is one
line (see "Pull request titles" in [CONTRIBUTING.md](../CONTRIBUTING.md)).
The line sits in the pull request's `## Changelog` section, and after the
merge `.github/workflows/changelog.yml` writes it under "Unreleased" in the
CHANGELOG.

The dialog behind "Update available" shows:

- on a `:main` image or a desktop checkout: the lines merged since the
  running build;
- on a `:latest` image: the release notes of every version in between.

The hourly update check reads both from GitHub
(`src/services/update_check.py`). A pull request without a fitting title (a
bot's, say) gets one before merging. Afterwards the merge commit can't
change anymore.

> *TL;DR: the changelog is written with every merge, and the app shows it
> from there.*

## The version

`VERSION` in `src/config.py` is the version the app shows in its sidebar. A
release needs a plain `X.Y.Z` there, no `-beta` suffix. The release
workflow refuses anything else, because the TrueNAS catalog's update bot
(Renovate) follows plain version numbers on its own and would need a custom
rule for anything else. The "beta" tag next to the logo in the top bar is
what says Curatarr is still in beta, and everyone sees it.

- **Patch** (`1.3.1`): fixes only.
- **Minor** (`1.4.0`): new features, your settings keep working.
- **Major** (`2.0.0`): an update where you have to do something.

> *TL;DR: plain `X.Y.Z`. Patch for fixes, minor for features, major when
> you have to do something.*

## Steps

The examples use `X.Y.Z` for the new version and `A.B.C` for the last one.

1. **Check "Unreleased" against what got merged** since the last release,
   so nothing is missing:

   ```bash
   git log vA.B.C..main --first-parent --format='%s%n%b' | grep -E '^(New|Fixed|Security):'
   ```

   `--first-parent` reads the merges and squash commits on main, never a
   pull request's own commits. Every line it prints should already be under
   "Unreleased", add any that's missing. Then set `VERSION` in
   `src/config.py`, rename the "Unreleased" heading to the version with
   today's date, and merge that to `main`.

   The CHANGELOG section is the whole public record of a release. The
   long story of what broke and how it was found stays in my devlog.
   Anything that does go public gets the same check as anything public: no
   titles from a real library, no names, they/them.

2. **Tag the merge commit** and push the tag:

   ```bash
   git tag vX.Y.Z <merge-commit>
   git push origin vX.Y.Z
   ```

3. **Let the `docker` workflow run.** It builds and tests the image again,
   checks that the tag is `v` + `VERSION` and a plain `X.Y.Z`, and
   publishes `:X.Y.Z` and `:latest`.

4. **Publish the release page** with its notes. A tag alone shows no notes
   on GitHub's Releases list (1.1.0 and 1.2.0 had only their tags for a
   while):

   ```bash
   gh release create vX.Y.Z --verify-tag --title "Curatarr vX.Y.Z" \
     --notes-file release-notes.md --latest
   ```

   The notes are not the CHANGELOG section, that one lists every pull
   request. They look like the earlier releases:
   - a heading with the version's one-line theme
   - two or three sentences on what the release is about
   - themed sections of short bullets (what a user notices, not how it was
     built)
   - an **Upgrade** section (desktop, container, settings, one-time steps)
   - a link to `CHANGELOG.md`

   Nothing private in there: no names, addresses, hostnames or tokens.
   `--latest` only for the newest version.

5. **The TrueNAS catalog**, once Curatarr is in it: its Renovate bot opens
   the catalog's update PR by itself. If that doesn't happen within a few
   days, change `app_version` and the image `tag` in the catalog app (and
   bump its `version`) by hand, as in
   [deploy/truenas/catalog/SUBMITTING.md](../deploy/truenas/catalog/SUBMITTING.md).

> *TL;DR: check the changelog, add a story if there is one, set the
> version, merge, tag, let CI publish the image, write the release page.*
