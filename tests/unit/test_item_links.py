"""Item ids written as links when the tracker is Jira (pm.adapters.item_links), and that P2's three kinds of post use it."""

from __future__ import annotations

import inspect
from datetime import datetime, timezone

import pytest
from spine.approval.proposals import PENDING, ProposalStore

from pm.adapters.item_links import link_items
from pm.adapters.jira_tracker import JiraTracker, JiraTrackerSettings, StatusMap
from pm.adapters.tracker import TrackerMock
from pm.approval import proposals as proposals_module
from pm.approval.service import ApprovalPolicy
from pm.channelbrief import proposal as channel_proposal
from pm.jobs import tracker_delta_job
from pm.reporting.scripted_summary import ScriptedSummaryGateway
from pm.scheduling.config import ProjectScheduleConfig

BASE = "https://dt3.example.invalid"


class PagesTracker:
    """A tracker that has item pages, for the helper's own tests."""

    def __init__(self, keys=("RSA", "VIZ")):
        self._keys = keys

    def project_keys(self):
        return self._keys

    def item_url(self, item_id):
        return f"{BASE}/browse/{item_id}"


def linked(text, tracker=None):
    return link_items(text, tracker or PagesTracker())


def test_an_id_of_a_project_the_tracker_reads_becomes_a_link_to_its_page():
    assert linked("RSA-12 moved from in_progress to in_review.") == f"[RSA-12]({BASE}/browse/RSA-12) moved from in_progress to in_review."


def test_several_ids_in_one_text_are_each_linked_and_the_words_between_are_untouched():
    assert linked("RSA-1 and VIZ-360, then RSA-22.") == f"[RSA-1]({BASE}/browse/RSA-1) and [VIZ-360]({BASE}/browse/VIZ-360), then [RSA-22]({BASE}/browse/RSA-22)."


@pytest.mark.parametrize("text", ['("RSA-5")', "'RSA-5'", "RSA-5.", "RSA-5,", "RSA-5:", "- RSA-5\n", "Owner: RSA-5;"])
def test_an_id_next_to_punctuation_is_still_linked(text):
    assert f"[RSA-5]({BASE}/browse/RSA-5)" in linked(text)


def test_text_that_only_looks_like_an_id_is_left_alone_because_its_project_is_not_one_the_tracker_reads():
    text = "UTF-8 and COVID-19 and PM-016 and RFC-1234 stay as they are."
    assert linked(text) == text


@pytest.mark.parametrize("text", ["xRSA-12", "RSA-12abc", "RSA-12-3", "RSA-", "RSA-x", "rsa-12", "https://dt3.example.invalid/browse/RSA-12", "path/RSA-12"])
def test_something_that_is_not_a_whole_id_is_not_linked(text):
    assert linked(text) == text


def test_an_existing_markdown_link_is_left_exactly_as_it_is_even_when_its_text_is_an_id():
    text = "see [RSA-12](https://elsewhere.example.invalid/x) and [the thread](https://teams.example.invalid/RSA-12)"
    assert linked(text) == text


def test_linking_twice_changes_nothing_more():
    once = linked("RSA-12 and VIZ-1")
    assert linked(once) == once


def test_a_tracker_with_no_item_pages_gets_its_text_back_unchanged():
    text = "PM-016 moved from in_progress to done. RSA-12 too."
    assert link_items(text, TrackerMock()) == text


def test_a_tracker_that_cannot_say_which_projects_it_reads_gets_its_text_back_unchanged():
    class OnlyUrls:
        def item_url(self, item_id):
            return "x"

    assert link_items("RSA-12", OnlyUrls()) == "RSA-12"


def test_the_jira_tracker_gives_the_address_of_an_items_page():
    settings = JiraTrackerSettings(base_url=BASE, email="e", token="t", projects=("RSA",), status_map=StatusMap({}))
    assert JiraTracker(settings).item_url("RSA-12") == f"{BASE}/browse/RSA-12"


# ---- the three kinds of post use it


def test_the_tracker_changes_post_writes_each_item_as_a_link_when_the_tracker_has_pages(seeded_db_path, monkeypatch):
    class Pages(PagesTracker):
        pass

    monkeypatch.setattr(proposals_module, "get_tracker", lambda db_path=None: Pages(keys=("PM",)))
    cfg = ProjectScheduleConfig(channel_id="19:real-channel@thread.tacv2", timezone="Asia/Colombo", working_days=["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"], morning_brief_time=__import__("datetime").time(8, 0), end_of_day_time=__import__("datetime").time(17, 45))
    moment = datetime(2026, 9, 16, 11, 30, tzinfo=timezone.utc)
    result = tracker_delta_job.run_tracker_delta_job(cfg, "real-channel", ScriptedSummaryGateway(), moment=moment, db_path=seeded_db_path, policy=ApprovalPolicy(approver_ids=frozenset({"sharon.silva"})))
    assert result.status == tracker_delta_job.SUMMARISED
    (proposal,) = ProposalStore(seeded_db_path).list_by_status(PENDING)
    assert f"[PM-016]({BASE}/browse/PM-016) moved from in_progress to done" in proposal.payload["content"]
    assert f"[PM-016]({BASE}/browse/PM-016)" in proposal.original_model_output["content"]  # what was stored as the proposal's original text is the same text


def test_with_the_mock_tracker_the_same_post_keeps_plain_ids(seeded_db_path):
    cfg = ProjectScheduleConfig(channel_id="19:real-channel@thread.tacv2", timezone="Asia/Colombo", working_days=["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"], morning_brief_time=__import__("datetime").time(8, 0), end_of_day_time=__import__("datetime").time(17, 45))
    moment = datetime(2026, 9, 16, 11, 30, tzinfo=timezone.utc)
    tracker_delta_job.run_tracker_delta_job(cfg, "real-channel", ScriptedSummaryGateway(), moment=moment, db_path=seeded_db_path, policy=ApprovalPolicy(approver_ids=frozenset({"sharon.silva"})))
    (proposal,) = ProposalStore(seeded_db_path).list_by_status(PENDING)
    assert "PM-016 moved from in_progress to done" in proposal.payload["content"] and "](" not in proposal.payload["content"].split("## What")[1]


@pytest.mark.parametrize(
    "function",
    [proposals_module._propose_summary, proposals_module.propose_morning_brief, channel_proposal.propose_channel_brief],
    ids=["end-of-day and tracker changes", "morning brief", "channel brief"],
)
def test_every_kind_of_post_passes_its_finished_text_through_the_link_helper(function):
    assert "link_items(" in inspect.getsource(function)
