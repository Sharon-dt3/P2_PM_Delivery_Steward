# One P2 per project (instances)

DEB makes one for each project. An instance is this same code started with `--instance <folder>`:

```bash
uv run python scripts/run_scheduler.py --instance instances/pm-jira-abc --mode log-only
```

The folder's `.env` holds only what differs from the main one:

| Setting | What it says |
|---|---|
| `BASE_SETTINGS` | the main settings file, for the sign-ins, the model and the approvers |
| `PM_TRACKER`, `PM_JIRA_PROJECTS` | the one project it reads |
| `PM_APPROVER_IDS` | who may decide something it holds back |
| `PM_CHANNEL_BRIEFS`, `PM_TEAMS_CHANNEL_IDS` | the channel picked for it (`name`, and `name=id`) |
| `PM_CHANNEL_TIMEZONE` | the clock that channel's reports run on |
| `PM_CHANNEL_WORKING_DAYS` | the days its reports run (default Monday to Friday) |
| `PM_CHANNEL_MORNING_AT`, `PM_CHANNEL_EVENING_AT` | when the morning brief (default 08:00) and the evening brief (default 17:45) go |
| `PM_WEEKLY_REPORT_AT`, `PM_WEEKLY_REPORT_TZ` | when the weekly report goes (default `Fri 18:00`, Asia/Colombo) |
| `PM_AGENT_NAME`, `PM_PROJECT_NAME` | said above and below every report |

Everything else is fixed in `src/pm/instance.py`: it works from its own folder (database, risk log, reports, logs), posts the tracker's morning brief,
end-of-day changes, risk gaps (10 minutes after the morning brief) and the weekly report. DEB's **Schedule** button on the Channels page sets
the times and days above, in this file and in the agent's manifest; restart the agent for them to take effect. A project with no sprint
running is briefed on what is blocked, under way or just done. When nothing is in hand there is no brief.
It takes nothing about channels or projects from the main file.

## Its channel's messages

An instance reads no channel itself. When a work summarizer reads the channel it was given (added in DEB, or one of the first channels), the briefs carry
what was said, and the lines become proposals: a risk-log entry for a blocker, and a change to the tracker where the tracker can be written. The
summarizer is looked for on every run (`pm.channel.summarizer`), so one added later needs no restart. With none, the briefs come from the tracker alone.
A line naming another project's item is left out. In a channel that several projects share, a blocker naming no item is left out too, since it cannot be
told whose it is. No commitment reminders or escalations are sent (they are off in the main agent too).

## Its commits

`PM_PROJECT_REPOS` in the instance's `.env` names its repositories (`github:owner/name`, comma separated; DEB writes it when the channel is chosen). The
day's commits of everyone are listed in the briefs, with the chat when there is a summarizer and on their own when there is not. A private repository is
read only if this Mac is signed in to GitHub for it.

## Approval cards

Once a day, after its channel's summary, an instance proposes the risk entries and ticket changes it finds in the chat (`PM_TRACKER_ONLY_BATCHES=1`). A new
risk-log entry is recorded without asking (`PM_AUTO_RECORD_RISKS=1`; put `0` in the instance's `.env` to have the project's approvers, `PM_APPROVER_IDS`,
asked first). A ticket change still waits for them. An instance has no card service of its own: the main one answers for every folder under `instances/`
(`PM_INSTANCE_CARDS`, `pm.api.instance_cards`). Each card says which project it is and names a `recipient`, and a button press is decided with that
project's own approvers and risk log.

`scripts/approve.py --instance <folder>` decides its proposals; `scripts/pm_test_message.py --instance <folder> --channel=<id>` shows that a channel
takes its posts.

## Azure DevOps

An instance for an Azure DevOps project has `PM_TRACKER=azure_devops` and `AZURE_DEVOPS_PROJECT`, and its `BASE_SETTINGS` names the `.env` of the agent
that already reads Azure DevOps (`../../../P2_PM_Delivery_Steward_azdo/.env`), for its token. Nothing it takes comes from this repository's `.env`.

A project with a mapping file in `config/azure_devops/` is read with it. Any other gets its own, written in its folder
(`config/azure_devops/<project>.yaml`) the first time it starts, from `config/azure_devops_default.yaml` and the project's own work item types. States
that are not in Azure DevOps' own processes show as UNMAPPED until they are added to that file.

`scripts/export_ado_projects.py` writes the organisation's list of projects, which DEB reads every hour to make an instance for each new one.
