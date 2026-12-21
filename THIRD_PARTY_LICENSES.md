# Third-party licenses

Curatarr is licensed under the GNU AGPL-3.0 (see [LICENSE](LICENSE)).
The components listed below were ported or derived from third-party
projects and remain under their original licenses, which are compatible
with the AGPL-3.0.

## Data sources (fetched at runtime, not redistributed here)

- [Anime-Lists](https://github.com/Anime-Lists/anime-lists): cross-service
  anime id mapping (`src/services/anime_mapping.py`)
- [anime-offline-database](https://github.com/cedya77/anime-offline-database):
  offline anime metadata (`src/services/anime_offline.py`), ODbL 1.0 and
  DbCL 1.0. Started by the manami-project, continued by cedya77 since the
  original was archived in 2026-07.
- TMDB, OMDb, Wikipedia and Wikidata, AniList, MyAnimeList, AnimeThemes,
  MusicBrainz, ListenBrainz, Last.fm, Deezer, OpenSubtitles, TheTVDB and
  fanart.tv: live metadata APIs, used per their terms, with the operator's
  own key where a service needs one. The Discogs data dump is read offline.
  Every service, what it gets and how to switch it off:
  [docs/EXTERNAL_SERVICES.md](docs/EXTERNAL_SERVICES.md).

## Barlow Condensed (SIL Open Font License 1.1)

`assets/fonts/BarlowCondensed-Medium.ttf`, the type on the posters of
Curatarr's shelves and playlists (`src/services/shelf_poster.py`).
Copyright 2017 The Barlow Project Authors; the licence is in
[assets/fonts/OFL-BarlowCondensed.txt](assets/fonts/OFL-BarlowCondensed.txt).

## SoulSync (MIT)

Portions of Curatarr are ported from or derived from
[SoulSync](https://github.com/Nezreka/SoulSync):

- `src/services/stale_guard.py`: implausible-mass-staleness guard
- `src/services/plex_playlists.py`: playlist reconcile mode (delta add/remove instead of delete+recreate)
- `src/database/models.py` / `src/services/media_enricher.py` / `src/routers/recommendations.py`: owner match-override layer ("Fix match")
- `src/routers/enrichment.py`: corrupt-source-id detector (dedupe_source_ids)

```
MIT License

Copyright (c) 2025 SoulSync

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```
