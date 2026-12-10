# Curatarr brand files

**Contents:** [What you can use them for](#what-you-can-use-them-for) ·
[The files](#the-files) ·
[Colours](#colours) ·
[Dashboards](#dashboards)

## What you can use them for

The code is AGPL-3.0, the name, logo and wordmark are not: all rights
reserved (see the License section of the [main README](../../README.md#license)).

The logo is mine, I paid for it. You can use it unchanged, and only where it
stands for Curatarr itself: the app on your dashboard or in your install, a
link to this repository, a post or video about Curatarr.

Not okay without asking me first:

- changing it, recolouring it or building something new from it,
- putting it on a fork, another app or anything that isn't Curatarr,
- merch or anything sold,
- making it look like Curatarr made or endorses something it didn't.

A fork is welcome to the code, under its own name and logo. For anything
not on this list, open a
[discussion](https://github.com/Randomname653/Curatarr/discussions) and ask.

> *TL;DR: it means Curatarr and nothing else. Anything beyond that, ask.*

## The files

| File | What it is |
|---|---|
| `curatarr-mark` | The mark: the C with the diamond. Favicon, tray, phone header |
| `curatarr-mark-dark` | The mark in one dark colour, for light backgrounds |
| `curatarr-mark-mono` | The mark in white, the source of the monochrome app icon |
| `curatarr-mark-classic` | The classic mark: the C in a four-part ring |
| `curatarr-logo` | Mark + "Curatarr", for dark backgrounds (sidebar, login, README) |
| `curatarr-logo-dark` | The same for light backgrounds |
| `curatarr-logo-classic` | The classic mark + "Curatarr" |
| `curatarr-logo-inline` | The mark standing in for the C ("Ⓒuratarr") |
| `curatarr-logo-inline-dark` | The same for light backgrounds |
| `curatarr-app-icon` | The app icon, full bleed: dark tile, ruby diamond |
| `curatarr-app-icon-classic` | The classic app icon |

Each comes as SVG and as a 1024 px PNG master. `python scripts/make_icon.py`
renders the favicon, the PWA and phone icons, the Windows `.ico` and the
social preview from these files.

> *TL;DR: SVG for anything that scales, PNG for everything else.*

## Colours

| | |
|---|---|
| Amber | `#EFB02C` |
| Light diamond | `#FFE3A4` |
| Ruby | `#E62C33` |
| Tile | `#1F242B` |

> *TL;DR: amber is the accent, ruby is for the diamond.*

## Dashboards

For a dashboard (Homarr, Homepage and the like) that asks for an icon URL:

```
https://raw.githubusercontent.com/Randomname653/Curatarr/main/frontend/icons/icon-transparent-512.png
```

That one is cut out. `icon-512.png` next to it is the dark tile.

> *TL;DR: copy the link, paste it, done.*
