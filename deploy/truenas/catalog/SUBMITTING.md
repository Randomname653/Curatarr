# Curatarr in the TrueNAS app catalog: how to submit

**Contents:** [Why](#why) ·
[Before](#before) ·
[The pull request](#the-pull-request) ·
[Later updates](#later-updates)

## Why

`curatarr/` is the app in the layout of the official catalog
([truenas/apps](https://github.com/truenas/apps), `ix-dev/community/<app>/`),
made from the Tautulli community app (one Python container, a web UI, one
data store). Until it's in the catalog, TrueNAS users install the
[custom app](../README.md) instead.

In the catalog TrueNAS shows the real Curatarr version on "Update" instead of
the custom app's own `1.0.0 -> 1.0.0`, updates come from the catalog, and
the icon and description are there without a script.

Everything below happens in public under my account, so I do it myself.
Their rules are in
[CONTRIBUTIONS.md](https://github.com/truenas/apps/blob/master/CONTRIBUTIONS.md).

> *TL;DR: in the catalog, Curatarr looks and updates like a real app. Not
> submitted yet.*

## Before

1. **A release.** The catalog pins a fixed image tag: publish one
   (`docs/RELEASING.md`), then set it in `ix_values.yaml` (`images.image.tag`)
   and in `app.yaml` (`app_version`). Both say `2.0.0`, the newest release.
2. **Icon and screenshots.** The catalog hosts them on the TrueNAS CDN:
   attach `assets/brand/curatarr-app-icon.png` and three screenshots from
   `docs/screenshots/desktop/` to the pull request. The reviewer uploads
   them, and the URLs in `app.yaml` already follow their pattern. The logo
   is mine ([assets/brand/README.md](../../../assets/brand/README.md)), and
   attaching it is my permission for that use.
3. **Say it's coming.** TrueNAS asks you to announce new work before you
   start, so nobody builds the same app twice: an issue at truenas/apps (what
   Curatarr is, why it's useful on TrueNAS, who maintains it), then a draft
   pull request. New apps go into the `community` train.

> *TL;DR: release, icon, announce. Then the pull request.*

## The pull request

In a fork of truenas/apps (the scripts need Docker, Python 3 with `pyyaml
psutil pytest pytest-cov bcrypt pydantic`, and `jq`; or `devbox shell`):

```bash
cp -r <this repo>/deploy/truenas/catalog/curatarr ix-dev/community/curatarr
./.github/scripts/port_validation.py        # is 30800 free? if not, take the next one it prints
devbox run copy-lib                         # vendors the library, fills lib_version_hash
./.github/scripts/generate_metadata.py --app curatarr --train community
./.github/scripts/ci.py --app curatarr --train community --test-file basic-values.yaml --render-only=true
./.github/scripts/ci.py --app curatarr --train community --test-file basic-values.yaml --wait=true
```

The last one starts Curatarr from the rendered compose file and waits for
its health check. Open the printed URL: the setup wizard has to come up.
Then open the pull request against `master`, with their app-addition
template, and attach the icon and screenshots.

Check against the current catalog before opening it, the rules move:
`lib_version` is the newest one under `library/` (2.3.22 on 2026-12-06),
and `ix_values.yaml`'s `container_utils_image` is the tag the other apps
use now (`1.1.2` on the same day).

> *TL;DR: copy, validate, render, start it once for real, then open it.*

## Later updates

A new release: Renovate updates `ix_values.yaml` and `app_version` in the
catalog by itself. Changes to the app's form or template: edit here and in
the catalog, and bump `version` in `app.yaml` (1.0.0 -> 1.0.1 ...).

> *TL;DR: releases update themselves. Form changes need a version bump.*
