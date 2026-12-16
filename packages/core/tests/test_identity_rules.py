from datetime import date

from apex_core.ingestion.identity_rules import (
    Decision,
    DriverCandidate,
    dates_agree,
    match_constructor,
    match_driver_by_name,
    match_driver_by_number,
)

VER = DriverCandidate(1, "VER", "Max", "Verstappen")
RIC = DriverCandidate(2, "RIC", "Daniel", "Ricciardo")
LAW = DriverCandidate(3, "LAW", "Liam", "Lawson")


def test_number_confirmed_by_code_links():
    match = match_driver_by_number([VER], code="VER", family_name="Verstappen")
    assert (match.decision, match.entity_id) == (Decision.LINK, 1)


def test_number_confirmed_by_family_name_with_accents():
    perez = DriverCandidate(7, None, "Sergio", "Pérez")
    match = match_driver_by_number([perez], code=None, family_name="Perez")
    assert match.entity_id == 7


def test_no_candidates_means_a_new_driver():
    assert match_driver_by_number([], code="TRK", family_name="Rookie").decision is Decision.NEW


def test_number_used_by_someone_else_is_held_not_guessed():
    match = match_driver_by_number([RIC], code="LAW", family_name="Lawson")
    assert match.decision is Decision.HOLD
    assert "Daniel Ricciardo" in match.reason


def test_mid_season_swap_on_same_number_picks_the_confirmed_driver():
    # Two drivers used the same number in one season; the code disambiguates.
    match = match_driver_by_number([RIC, LAW], code="LAW", family_name="Lawson")
    assert match.entity_id == 3


def test_name_fallback():
    assert (
        match_driver_by_name([VER, RIC], given_name="Max", family_name="VERSTAPPEN").entity_id == 1
    )
    assert (
        match_driver_by_name([VER], given_name="Lando", family_name="Norris").decision
        is Decision.NEW
    )
    twins = [
        DriverCandidate(8, None, "Nelson", "Piquet"),
        DriverCandidate(9, None, "Nelson", "Piquet"),
    ]
    assert (
        match_driver_by_name(twins, given_name="Nelson", family_name="Piquet").decision
        is Decision.HOLD
    )


def test_meeting_dates_must_agree_within_tolerance():
    assert dates_agree(date(2023, 6, 30), date(2023, 7, 2), date(2023, 6, 30), date(2023, 7, 2))
    assert dates_agree(None, date(2023, 7, 2), None, date(2023, 7, 4))
    assert not dates_agree(None, date(2023, 7, 2), None, date(2023, 7, 9))
    assert dates_agree(None, None, None, date(2023, 7, 9))


def test_constructor_votes_per_driver_meeting_pair():
    assert match_constructor([7, 7, 7]).entity_id == 7  # one team across all pairs
    assert match_constructor([7, 9]).decision is Decision.HOLD  # genuinely contradictory
    assert match_constructor([]).decision is Decision.NEW
