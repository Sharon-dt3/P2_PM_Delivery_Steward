# Building the Power Automate flows (PM-28)

Built by hand in the Power Automate maker portal (tenant DigitalT3, default environment). The API they call is real and tested.
What exists and what was verified (2026-10-08):

| Piece | State |
|---|---|
| Custom connector "PM Delivery Steward v2" | built, validated, real calls reach the API |
| Flow "PM approvals in Teams" (Recurrence, every 5 minutes) | rebuilt in the classic designer to claim new approvals and post each card once (see Flow A). The first version, with a manual trigger, was run once: card arrived in the approver's Teams chat (Workflows bot); **Approve** pressed in Teams called `/card_action` with `X-Authenticated-User` = the Teams responder's email; audit holds `proposal.approved` + `proposal.sent` with that approver |
| "Get decision card" follow-up post | **not built** |
| Copilot Studio agent "PM Delivery Steward" | built (instructions + 4 read-only tools); **not tested**: the environment is out of Copilot credits (`EnforcementUsageCredits`), a tenant admin has to add credits; not published to any channel |

## Once: register the connector (done once for the demo: connector "PM Delivery Steward v2")
1. Put the API where Microsoft's cloud can reach it: `uv run python scripts/run_copilot_api.py --db data/pm_demo.db` (reads `.env`: a long random
   `PM_COPILOT_API_KEY`, `PM_APPROVER_IDS`, `TEAMS_PUBLISHER_MODE`; `scripts/prepare_teams_demo.py` builds the demo database) and a tunnel in front of it
   (`ngrok http 8765` was used). `GET /health` through the public address should answer.
2. Generate the file to import: `uv run python scripts/generate_openapi.py --connector https://YOUR-ADDRESS --skip-ngrok-warning`
   (writes `data/pm_connector_openapi.json`; leave out `--skip-ngrok-warning` if the address is not a free ngrok tunnel).
3. Power Automate, Custom connectors, New, **Import an OpenAPI file** (not "from URL": see below), choose that file, Continue, Create connector.
   The Security step is already API Key, header `X-API-Key`; the actions are named ListPendingApprovals, CardAction, GetDecisionCard, ListRisks, ExplainRisk, Health.
4. Test tab, New connection: paste the value of `PM_COPILOT_API_KEY`. Test `Health` and `ListPendingApprovals`: status 200, "Validation succeeded".

Things that cost time and are now handled:
- **Import from URL fails behind a free ngrok tunnel**, and so does every connector call: ngrok serves a browser warning page (HTML) to a browser-like
  caller, which is what Microsoft's importer and runtime look like. Import the FILE, and generate it with `--skip-ngrok-warning`, which makes every
  action send `ngrok-skip-browser-warning` as a hidden parameter. A tunnel without that page (a hosted address) does not need it.
- The importer insists that a hidden (internal) parameter with a default is marked required; the generator does.
- The importer is dependable with OpenAPI 3.0, so the generator converts the API's 3.1 document (optional fields become `nullable`).
- The API key is a connection setting: never put it in the file, a flow or the card.

## Flow A: ask for approvals ("PM approvals in Teams", Recurrence every 5 minutes)
Shape: **Recurrence** (Interval 5, Frequency Minute) -> **Claim new approvals** -> **Apply to each** over `@body('Claim_new_approvals')?['approvals']`
[Teams **Post adaptive card and wait for a response** -> **Approve or reject from a card**].

- **Claim new approvals** (`POST /claim_new_approvals`, operationId `ClaimNewApprovals`) returns only the pending proposals whose card has not been sent yet,
  and records `proposal.card_sent` in the audit in the same transaction, so overlapping runs cannot send one card twice. A proposal still pending after
  `PM_CARD_RESEND_HOURS` (default 24, 0 = never) comes back once as a reminder. A decided proposal never comes back. A proposal older than `PM_CARD_MAX_AGE_DAYS` (default 7, 0 = no limit) gets no card at all, first or reminder; it stays pending and can still be decided on the approval page or in DEB.
- **Who a card goes to:** each entry of `approvals` names a `recipient`, the approver of the project it belongs to. Set the Teams action's Recipient
  to the expression `items('Apply_to_each')?['recipient']` (the loop's own name, if it was renamed), and turn on the loop's Concurrency control: the
  action waits for an answer, so a loop that runs one at a time holds every other person's card behind the first one nobody has answered.
- Fields on "Approve or reject from a card": `Action` = `data.action`, `Proposal Id` = `data.proposal_id`, `Edited Content` = `data.edited_content`,
  `Severity` = `data.severity` (risk-log cards only; empty for the others), `X-authenticated-user` = `responder.email` (from the Teams action's own output,
  never from the card). `Reason` is not mapped: the card does not collect one.
- A risk-log proposal's card has a severity picker, Approve and Reject; a tracker batch's card has Approve (writes the items and comments to the tracker)
  and Reject; a channel brief's card has Approve (posts it) and Reject.
- **The loop input must be an expression, not text.** Typing `@body(...)` into "Select an output from previous steps" saves it as the literal string
  `@@body(...)`, and every run then fails with "foreach ... is of type 'String'". Click the field, open the **Expression** tab (the dynamic content
  panel needs a wide window to show it), type `body('Claim_new_approvals')?['approvals']`, OK; the field then shows a purple `body(...)` token.
- A claim marks cards as sent before the flow posts them, so a failed run loses them. Put them back with
  `uv run python scripts/release_cards.py --db data/pm.db --reason "..." --all-pending` (writes `proposal.card_unsent`; the next claim sends them again).
  Check the flow's run history after any change.
- Do not save the flow before the API runs the version that has `/claim_new_approvals`: a saved scheduled flow starts at once and would call a missing
  endpoint every 5 minutes. Restart the API first, then save.
- Not built: a follow-up "decision card" post (`GetDecisionCard`) after the decision.

## Flow B: nothing to build for delivery
The brief and the end-of-day summary are posted by the approval, through the Power Automate flow P1 already uses
(`POWER_AUTOMATE_FLOW_URL`). The same flow posts into any allowlisted channel from the `{action_type, target, content}` it is given.

## Copilot Studio agent
Built: agent "PM Delivery Steward" with `agent_instructions.md` as its instructions and four tools from the **v2** connector: List risks,
Explain a risk, List pending approvals, Get the decision card. Deliberately NOT given: Approve or reject from a card (a decision is a button
press on a card by an approver, never the agent) and Health check. The default "Search all websites" knowledge source was removed so the
agent can only say what a tool returned.

Not done: the test pane refuses every message ("This environment is out of credits", `EnforcementUsageCredits`), so the agent has not been
exercised. A tenant admin adds Copilot credits, then test the three questions in `agent_instructions.md` (open risks, tell me about RISK-002,
did the brief send) in the Preview tab before publishing to Teams. The Preview pane is hidden (display:none) in a narrow window; widen it.
