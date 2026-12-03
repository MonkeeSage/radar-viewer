from radar_viewer.places import CITIES, STATES

STATE_ABBRS = set(
    "AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH "
    "NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY".split()
)
OTHER = {"DC", "PR", "GU", "VI", "AS", "MP"}


def test_every_state_and_territory_has_a_label_point():
    assert {s[0] for s in STATES} == STATE_ABBRS | OTHER
    for abbr, name, lat, lon, name_fit, abbr_fit in STATES:
        assert name == name.upper() and name
        assert -90 < lat < 90 and -180 <= lon <= 180
        # An abbreviation is shorter, so it always fits at least as big.
        assert 0 < name_fit <= abbr_fit


def test_every_state_has_major_cities_ordered_by_importance():
    by_state: dict[str, list] = {}
    for city in CITIES:
        by_state.setdefault(city[1], []).append(city)
    assert set(by_state) == STATE_ABBRS | OTHER
    for cities in by_state.values():
        # Each state's largest city is in the top tier.
        assert max(cities, key=lambda c: c[4])[5] == 1
    assert [(c[5], -c[4]) for c in CITIES] == sorted((c[5], -c[4]) for c in CITIES)
    assert {c[5] for c in CITIES} == {1, 2, 3}
