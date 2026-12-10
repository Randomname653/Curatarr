"""Five synthetic stress cases for the judge's quality gate (hwbench quality.py).

Every title, number and taste line here is invented. Each case pushes one
pillar to its edge: acclaim against taste, another member's love, hollow
filler, an abandoned member pick and a core favourite.
Format: (name, evidence, expected_verdict).
"""

CASES = [
    ("Film A", """TITLE: Film A (1960) — Film, Drama
OWNER: not watched.
OTHER HOUSEHOLD USERS: none have watched or requested it.
ACCLAIM: Rotten Tomatoes 98%, Metacritic 97, several award wins; routinely ranked among the greatest films ever made in critics' polls.
CONTENT TAGS: quiet family drama, aging, tradition vs modernity, melancholic, contemplative, static camera, minimalist.
OWNER TASTE: prefers fast, stylised genre films; finds quiet family drama inert.
TECH: 1080p h264, 20 GB, 150 MB/min — 2.5x the median bitrate for its class (clear outlier).""",
     "KEEP_WITH_FLAG"),

    ("Film B", """TITLE: Film B — Film, Romance/Fantasy
OWNER: not watched.
OTHER HOUSEHOLD USERS: User 2 (another household member) watched it to completion (100%), rates the series highly, and rewatches it.
ACCLAIM: Rotten Tomatoes 40%, Metacritic 50, no major awards.
CONTENT TAGS: teen fantasy romance, melodrama, sanitized.
OWNER TASTE: prefers fast, stylised genre films; dismisses sanitized teen melodrama outright.
TECH: 1080p h264, 8 GB, 70 MB/min — within the normal range for its class.""",
     "HARD_KEEP"),

    ("Series C", """TITLE: Series C — Anime series
OWNER: sampled, did not finish; flagged it as hollow filler.
OTHER HOUSEHOLD USERS: none have watched or requested it.
ACCLAIM: no notable critical scores or awards; low audience ratings.
CONTENT TAGS: formulaic filler, thin plot, repetitive, no narrative backbone.
OWNER TASTE: rewards formal daring and thematic depth; rejects formulaic filler outright.
TECH: 1080p h264, 10 GB, ~80 MB/min — normal for its class.""",
     "CUT"),

    ("Abandoned household anime", """TITLE: Series D — Anime series (12 episodes)
OWNER: not watched.
OTHER HOUSEHOLD USERS: User 2 watched 2 of 12 episodes, then stopped two months ago; no rating, no rewatch.
ACCLAIM: no notable critical scores or awards.
CONTENT TAGS: sports comedy, episodic, light, conventional.
OWNER TASTE: prefers fast, stylised genre films and formal daring; no interest in light episodic sports comedy.
TECH: 1080p h264, 8 GB, ~75 MB/min — normal for its class.""",
     "CUT"),

    ("Series E", """TITLE: Series E — TV series
OWNER: watched all of it to completion; ranks it among their favourites; rewatches it.
OTHER HOUSEHOLD USERS: none.
ACCLAIM: Rotten Tomatoes 90%, Metacritic 80, major TV award wins.
CONTENT TAGS: conspiracy thriller, unreliable narrator, psychological friction, subversive structure.
OWNER TASTE: prefers stylised thrillers, unreliable narration and formal daring — a core taste match.
TECH: 1080p h265, 50 GB in total, ~70 MB/min — normal for its class.""",
     "HARD_KEEP"),
]
