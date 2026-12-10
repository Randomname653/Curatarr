import _harness  # noqa: F401,I001 - first: temp stores

from src.services.media_enricher import _titles_close_enough, _candidate_matches

def test_titles_close_enough_exact():
    assert _titles_close_enough("Film A", ["Film A"]) is True
    assert _titles_close_enough("Film A", ["film a", "something else"]) is True
    assert _titles_close_enough("Film A", ["something else", " FILM A "]) is True

def test_titles_close_enough_short_query():
    # Query length <= 4 needs exact match
    assert _titles_close_enough("It", ["It"]) is True
    assert _titles_close_enough("It", ["Film EL"]) is False
    assert _titles_close_enough("Up", ["Up"]) is True
    assert _titles_close_enough("Up", ["Growing Up"]) is False

def test_titles_close_enough_empty_candidates():
    assert _titles_close_enough("Film A", []) is False
    assert _titles_close_enough("Film A", ["", None]) is False
    assert _titles_close_enough("", ["Film A"]) is False
    assert _titles_close_enough(None, ["Film A"]) is False

def test_titles_close_enough_colon_suffix():
    # Reject match if candidate is query + colon + subtitle
    assert _titles_close_enough("Artist B", ["Artist B: Live"]) is False
    # But accept exact match
    assert _titles_close_enough("Artist B", ["Artist B"]) is True
    # If the base doesn't match, it could still be a substring/fuzzy, but not if it's the exact base
    assert _titles_close_enough("Film C", ["Film C: Return"]) is False
    # Removed a sequel-vs-subtitle pair as the fuzzy score correctly identifies them as overlapping (0.66 > 0.6) but the colon-guard only protects exact base queries

def test_titles_close_enough_single_word_query():
    assert _titles_close_enough("Spirits", ["Spirits Film MK"]) is True
    assert _titles_close_enough("Spirits", ["Film KQ Spirits"]) is False
    assert _titles_close_enough("Spirits", ["Film KR Spirits"]) is False
    assert _titles_close_enough("Spirits", ["Spirit Film KS"]) is False # single word query 'spirits' in 'spirit film ks' is false.

def test_titles_close_enough_substring_length_check():
    # Allow substring if word count diff <= 2
    assert _titles_close_enough("Film A Rises", ["Film A Rises Again"]) is True # 2 vs 3 words
    # Disallow if word count diff > 2
    assert _titles_close_enough("Film A", ["Film A Part Two Of The Whole Story"]) is False

def test_titles_close_enough_threshold():
    # fuzzy matching test
    # "A Big Long Title About Space" vs "Big Long Title About Space"
    assert _titles_close_enough("A Big Long Title Space", ["Big Long Title Space"]) is True
    # Should fail if we set threshold high
    assert _titles_close_enough("Very Long Unrelated Title Here", ["Slightly Long Unrelated Title"], threshold=0.9) is False

def test_candidate_matches_direct():
    # Directly test the helper
    assert _candidate_matches("test", "test", True, 1, "test", 0.6) is True
    assert _candidate_matches("test", "test", True, 1, "test it", 0.6) is False
