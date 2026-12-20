"""A music profile keeps the label of the sources it came from: the batch
path must not rename it to MusicBrainz + Last.fm when SoulSync or Discogs
supplied the data.

    python tests/test_music_source_label.py
"""
from _harness import check  # noqa: I001 - first: temp stores

import asyncio

import src.services.media_enricher as me


async def _summary(raw):
    return {"title": raw["title"], "genres": ["rock"], "source": f"{raw['source']}+llm"}


async def _stored(profile, **kw):
    return True


me.summarize_with_small_llm = _summary
me.store_profile_vector = _stored

raw = {"title": "Artist A", "media_type": "music", "source": "soulsync+discogs",
       "_plex_rating_key": "music:1"}
profile = asyncio.run(me.process_and_save(raw))
check("the batch path keeps the music sources' own label",
      profile and profile["source"] == "soulsync+discogs+llm", profile and profile["source"])

fallback = {"title": "Artist B", "media_type": "music", "source": "musicbrainz",
            "_plex_rating_key": "music:2"}


async def _rule_based(raw):
    return {"title": raw["title"], "genres": [], "source": f"{raw['source']}+rule_based"}


me.summarize_with_small_llm = _rule_based
profile = asyncio.run(me.process_and_save(fallback))
check("...and a fallback without the model stays marked as one",
      profile and profile["source"] == "musicbrainz+rule_based", profile and profile["source"])

check.done()
