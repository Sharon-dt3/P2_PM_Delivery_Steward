# The risk follow-up agent (observe-only)

Once a working day a model looks at each **open** entry in the risk log and says whether it is still a risk, whether anyone needs asking, whom, how urgently and in what
words. It writes the judgement down for a person to read. It does not send a message, make a proposal or touch the log or the tracker: its modules import nothing that can
(a test checks it).

| | |
|---|---|
| Turn it on | `PM_RISK_AGENT=1`, or `--risk-agent` on `scripts/run_scheduler.py` (it needs `--channel-briefs`). Off unless set: it spends model calls. |
| When | 25 minutes after the first channel's morning brief, after the gap detector, on that channel's working days. |
| What it is shown | The entry, the item it is about (status, assignee as an id), the item's last moves and comments, and who can be asked (the item's assignee and the lead, as ids). Quiet hours and the risk's age are worked out in code. No names. |
| What it answers | status (open, resolved, not a risk), action (none, wait, nudge, escalate), who, urgency, a draft with `{person}` where a name goes, the facts it rests on with a quote from each, a confidence. |
| What code keeps | A cited fact must be one it was shown and the quote must be in it (12 characters or more). A nudge needs an assignee and 24 hours of quiet on the item; an escalation needs a lead and 72 hours; both need evidence that checks out and confidence of 0.5 or more. Otherwise the action becomes `wait` and the reason is written next to it. "Resolved" needs a cited fact about the item itself, not only the entry. Who it goes to is chosen in code (assignee or lead), whatever the model names. |
| When it looks again | When what it would be shown has changed, or after 24 hours if it was still open. A resolved or not-a-risk entry is not looked at again for time alone. |
| Cost | At most 10 looks a pass and `PM_RISK_AGENT_CALLS_A_DAY` (30) a day. Two failures end a pass. |
| Where it is written | The `risk_judgements` table in `data/pm.db` (migration 0009), with model, prompt version and token counts. |
| Reading it | `sqlite3 data/pm.db "select risk_id, status, action, who_person_id, note from risk_judgements order by id desc"` |

`PM_RISK_AGENT_SENDS` only changes one sentence in the prompt (what the model is told its words come to). Nothing sends yet: acting on a judgement, through DEB's traffic control, is a later step,
as it was for the blocker agent in P1 (observe first, then act).
