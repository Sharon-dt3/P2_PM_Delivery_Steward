"""Item ids are found by one shared rule, built from the tracker's own projects (pm.item_keys)."""

from __future__ import annotations

import pytest

from pm import item_keys
from pm.adapters.tracker import TrackerMock
from pm.item_keys import SHAPE_ONLY, ItemKeys, is_item_key_shape, item_keys_of, shape

JIRA = ItemKeys(("RSA", "CAG", "VIZ", "RDR"))


class Projects:
    def __init__(self, *keys):
        self._keys = keys

    def project_keys(self):
        return self._keys


class Unreachable:
    def project_keys(self):
        raise RuntimeError("Jira did not answer")


# --- finding ids ---------------------------------------------------------------------------------------------------------------

def test_the_ids_of_the_trackers_projects_are_found_in_the_order_they_are_named():
    assert JIRA.find("RSA-91 is blocked by CAG-241, then VIZ-360") == ["RSA-91", "CAG-241", "VIZ-360"]


def test_an_id_named_twice_is_found_once():
    assert JIRA.find("RSA-91 again RSA-91") == ["RSA-91"]


def test_something_that_only_looks_like_an_id_is_not_one_when_the_projects_are_known():
    assert JIRA.find("saved as UTF-8, see ISO-8601 and COVID-19") == []


@pytest.mark.parametrize("text", ["XRSA-91", "ABC-RSA-91", "RSA-91-x", "RSA-91x", "RSA_91", "rsa-91", "RSA-"])
def test_text_that_is_not_an_id_names_no_item(text):
    assert JIRA.find(text) == []


@pytest.mark.parametrize("text, expected", [
    ("(RSA-91)", ["RSA-91"]), ("RSA-91.", ["RSA-91"]), ("RSA-91,CAG-1", ["RSA-91", "CAG-1"]), ("fix RSA-91/CAG-1", ["RSA-91", "CAG-1"]),
    ("see https://x.atlassian.net/browse/RSA-91", ["RSA-91"]), ('"RSA-91"', ["RSA-91"]), ("RSA-91's", ["RSA-91"]),
])
def test_an_id_is_found_next_to_punctuation(text, expected):
    assert JIRA.find(text) == expected


def test_a_new_project_is_found_as_soon_as_the_tracker_lists_it():
    assert ItemKeys(("RSA",)).find("NEW-5") == []
    assert ItemKeys(("RSA", "NEW")).find("NEW-5") == ["NEW-5"]


def test_a_project_key_of_any_length_works():
    long_keys = ItemKeys(("PROJECTLONGKEY", "A1"))

    assert long_keys.find("PROJECTLONGKEY-7 and A1-2") == ["PROJECTLONGKEY-7", "A1-2"]


def test_a_key_that_starts_another_key_is_not_cut_short():
    keys = ItemKeys(("RSA", "RSAX"))

    assert keys.find("RSAX-12 RSA-3") == ["RSAX-12", "RSA-3"]


def test_the_projects_are_matched_as_text_not_as_patterns():
    assert ItemKeys(("A.B",)).find("AXB-1 A.B-2") == ["A.B-2"]


def test_without_a_project_list_the_general_shape_is_used():
    assert SHAPE_ONLY.find("RSA-91 and PM-031 and rsa-1") == ["RSA-91", "PM-031"]


def test_the_first_id_is_none_when_there_is_none():
    assert JIRA.first("nothing here") is None and JIRA.first(None) is None and JIRA.first("x RSA-1 CAG-2") == "RSA-1"


# --- is it an id ---------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("value", ["RSA-91", "CAG-1"])
def test_a_value_that_is_exactly_one_id_is_a_key(value):
    assert JIRA.is_key(value)


@pytest.mark.parametrize("value", ["", None, "RSA-91 ", " RSA-91", "RSA-91 CAG-1", "RSA", "XYZ-1", "rsa-91"])
def test_anything_else_is_not(value):
    assert not JIRA.is_key(value)


@pytest.mark.parametrize("value", ["PM-023", "RSA-91", "PROJECT-7", "A1-7"])
def test_the_shape_check_accepts_the_id_of_any_tracker(value):
    assert is_item_key_shape(value)


@pytest.mark.parametrize("value", ["", None, "TICKET 9", "9-TICKET", "rsa-91", "RSA-", "RSA-91 ", "TOOLONGKEYS-9", "R-1"])
def test_the_shape_check_refuses_what_is_not_an_id(value):
    assert not is_item_key_shape(value)


# --- the plan's own rows -------------------------------------------------------------------------------------------------------

def test_a_plan_row_is_not_an_item_when_asked_not_to_count_it():
    keys = ItemKeys(("PM",))

    assert keys.find("PM-29 and PM-031", plan_rows_are_not_items=True) == ["PM-031"]
    assert keys.find("PM-29 and PM-031") == ["PM-29", "PM-031"]


def test_the_plan_row_rule_never_touches_another_projects_short_ids():
    assert ItemKeys(("PM", "RSA")).find("RSA-91 PM-29", plan_rows_are_not_items=True) == ["RSA-91"]


# --- where the projects come from ----------------------------------------------------------------------------------------------

def test_the_projects_come_from_the_tracker():
    assert item_keys_of(Projects("RSA", "CAG")).find("RSA-1 CAG-2 VIZ-3") == ["RSA-1", "CAG-2"]


def test_the_seeded_mock_tracker_holds_the_pm_projects(seeded_db_path):
    keys = item_keys_of(TrackerMock(db_path=seeded_db_path))

    assert keys.projects == ("PM",) and keys.find("PM-031") == ["PM-031"]


def test_a_tracker_that_cannot_list_its_projects_gives_the_general_shape():
    assert item_keys_of(object()) is SHAPE_ONLY and item_keys_of(Projects()) is SHAPE_ONLY


def test_a_tracker_that_stops_answering_gives_the_last_list_it_gave():
    item_keys_of(Projects("RSA"))

    assert item_keys_of(Unreachable()).find("RSA-1 CAG-2") == ["RSA-1"]


def test_a_tracker_that_never_answered_gives_the_general_shape():
    item_keys.reset_last_good()

    assert item_keys_of(Unreachable()) is SHAPE_ONLY


# --- the general shape can be changed --------------------------------------------------------------------------------------------

def test_the_general_shape_can_be_replaced_from_the_environment(monkeypatch):
    monkeypatch.setenv("PM_ITEM_KEY_PATTERN", r"[A-Z]{3,}")

    assert SHAPE_ONLY.find("ABCDEF-1 AB-2") == ["ABCDEF-1"]
    assert not is_item_key_shape("AB-2") and is_item_key_shape("ABC-2")


def test_a_pattern_that_is_not_valid_is_an_error_that_says_so(monkeypatch):
    monkeypatch.setenv("PM_ITEM_KEY_PATTERN", "[A-Z")

    with pytest.raises(ValueError, match="PM_ITEM_KEY_PATTERN"):
        shape()


def test_the_environment_does_not_change_ids_matched_from_the_trackers_own_projects(monkeypatch):
    monkeypatch.setenv("PM_ITEM_KEY_PATTERN", r"[A-Z]{9}")

    assert JIRA.find("RSA-91") == ["RSA-91"]
