from radar_viewer import fuzzy

STATIONS = [
    "KFDR Frederick FDR",
    "KFWS Dallas/Fort Worth FWD",
    "KGRK Central Texas (Fort Hood) FWD",
    "TDFW Dallas/Fort Worth Intl Airport FWD",
    "KABX Albuquerque ABQ",
]


def test_score_requires_characters_in_order():
    assert fuzzy.score("fws", "KFWS Dallas") is not None
    assert fuzzy.score("swf", "KFWS") is None
    assert fuzzy.score("", "anything") == 0


def test_substring_beats_scattered_and_word_start_beats_inside():
    assert fuzzy.score("fort", "Fort Worth") > fuzzy.score("fort", "Frederick Port")
    assert fuzzy.score("worth", "Fort Worth") > fuzzy.score("orth", "Fort Worth")


def test_rank_matches_every_word_best_first():
    assert fuzzy.rank("fort worth", STATIONS, str)[:2] == [STATIONS[1], STATIONS[3]]
    assert fuzzy.rank("abq", STATIONS, str) == [STATIONS[4]]
    assert fuzzy.rank("kfws", STATIONS, str)[0] == STATIONS[1]
    # Typos with letters left out still find it.
    assert fuzzy.rank("albqrq", STATIONS, str) == [STATIONS[4]]
    assert fuzzy.rank("", STATIONS, str) == STATIONS
    assert fuzzy.rank("zzz", STATIONS, str) == []
