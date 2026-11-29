# Releasing a version

Two image tracks:

- **`:main`** (and `:sha-<commit>`): every push to `main`, every merge. For
  the maintainer's own NAS and anyone who wants changes first.
- **`:latest`** and **`:X.Y.Z`**: a **release**. `:X.Y.Z` never moves; it is
  what a TrueNAS catalog app pins (`deploy/truenas/catalog/`). `:latest`
  moves with each release, so whoever pulls `:latest` gets only what was
  released on purpose, never a merge in between.

Each image knows its track (`CURATARR_BUILD_TRACK`): "Update available"
under the sidebar offers a `:latest` install the next release and a `:main`
install the next merge, each with the tag to pull.

## What changed, as the app shows it

Like Sonarr and Radarr, the list is written while merging, not at release
time: a pull request titled `New: …`, `Fixed: …` or `Security: …` is one
line (CONTRIBUTING.md, "Pull request titles"), and the same pull request
adds that line under "Unreleased" in the CHANGELOG. The dialog behind "Update
available" lists the lines merged since the running build (a `:main` image,
a desktop checkout) or the release notes of every version in between (a
`:latest` image), read from GitHub by the hourly update check
(`src/services/update_check.py`). Before merging, give a pull request
without a fitting title (a bot's, say) one; afterwards the merge commit
cannot change.

## The version

`VERSION` in `src/config.py` is the version the app shows in its sidebar.
A release needs a plain `X.Y.Z` there (no `-beta` suffix): the release
workflow refuses anything else, because the TrueNAS catalog's update bot
(Renovate) follows plain semantic versions on its own and would need a
custom rule for anything else. The "beta" badge next to the logo says that
Curatarr is in beta; only the owner sees it (household members get the
logo alone).

- **Patch** (`1.1.1`): fixes only.
- **Minor** (`1.2.0`): new features, settings keep working.
- **Major** (`2.0.0`): an update that needs the user to do something.

## Steps

1. Check the "Unreleased" section against what was merged since the last
   release, so nothing is missed:

   ```bash
   git log v1.2.1..main --first-parent --format='%s%n%b' | grep -E '^(New|Fixed|Security):'
   ```

   `--first-parent` reads the merges and squash commits on main, never a
   pull request's own commits. Every line it prints should already be under
   "Unreleased"; add any that is missing. Set `VERSION` in `src/config.py`,
   move the "Unreleased" heading to the version with today's date, merge
   that to `main`.
2. Tag the merge commit and push the tag:

   ```bash
   git tag v1.1.0 <merge-commit>
   git push origin v1.1.0
   ```

3. The `docker` workflow builds and tests the image again, checks that the
   tag is `v` + `VERSION`, and publishes `:1.1.0` and `:latest`.
4. Publish the release page with its notes. A tag alone shows no notes on
   GitHub's Releases list (1.1.0 and 1.2.0 had only their tags for a while):

   ```bash
   gh release create v1.1.0 --verify-tag --title "Curatarr v1.1.0" \
     --notes-file release-notes.md --latest
   ```

   The notes are not the CHANGELOG section, which runs to hundreds of lines.
   They follow the earlier releases: a heading with the version's one-line
   theme, two or three sentences on what the release is about, themed
   sections of short bullets (what a user notices, not how it was built), an
   **Upgrade** section (desktop, container, settings or one-time steps), and
   a link to `CHANGELOG.md`. Nothing private: no names, addresses, hostnames
   or tokens. `--latest` only for the newest version; a `-beta` tag is
   `--prerelease`.
5. Once the app is in the TrueNAS catalog: its Renovate bot opens the
   catalog's update PR by itself. If it does not within a few days, change
   `app_version` and the image `tag` in the catalog app (and bump its
   `version`) by hand, as in `deploy/truenas/catalog/SUBMITTING.md`.
