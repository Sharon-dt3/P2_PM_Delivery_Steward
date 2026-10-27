"""The audit trail always says what the agent originally proposed, whatever kind of proposal it was.

`describe()` used to print only a field called `content`, so a risk-log proposal (a description, an impact, a mitigation) or a batch from a channel record (a list of
items) showed an empty "The agent originally proposed:". The data was stored; the trail just did not say it.
"""

from __future__ import annotations

from pm.approval.audit import original_as_text


def test_a_message_shows_its_text():
    assert original_as_text({"content": "Good morning: 3 items moved."}) == "Good morning: 3 items moved."


def test_a_risk_log_proposal_shows_its_description_impact_and_mitigation():
    text = original_as_text({"description": "RSA-97 is blocked.", "impact": "Blocked for 7 days.", "mitigation": "Resolve the blocker.", "lines": [], "dropped": []})

    assert text.splitlines() == ["Description: RSA-97 is blocked.", "Impact: Blocked for 7 days.", "Mitigation: Resolve the blocker."]


def test_a_risk_log_proposal_without_a_mitigation_leaves_that_line_out():
    assert "Mitigation" not in original_as_text({"description": "d", "impact": "i"})


def test_a_batch_from_a_channel_record_lists_each_item():
    text = original_as_text({"items": [
        {"kind": "comment", "item_id": "RSA-141", "body": "From the channel: notes done."},
        {"kind": "create", "title": "Import cannot start"},
        {"kind": "new_risk", "related_item_id": "CAG-241", "title": "Waiting on the client"},
        {"kind": "new_risk", "related_item_id": None, "title": "No credentials"},
    ]})

    assert text.splitlines() == [
        "- comment on RSA-141: From the channel: notes done.", "- create an item: Import cannot start",
        "- risk entry about CAG-241: Waiting on the client", "- risk entry about no item: No credentials"]


def test_a_shape_nobody_planned_for_is_shown_whole_not_as_nothing():
    text = original_as_text({"something": "new", "n": 3})

    assert '"something": "new"' in text and '"n": 3' in text


def test_an_empty_original_is_empty():
    assert original_as_text({}) == ""
