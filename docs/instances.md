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
| `PM_AGENT_NAME`, `PM_PROJECT_NAME` | said above and below every report |

Everything else is fixed in `src/pm/instance.py`: it works from its own folder (database, risk log, reports, logs), posts the tracker's morning brief
(08:00), end-of-day changes (17:45), risk gaps and the weekly report (Friday 18:00), Monday to Friday, and reads no chat. A project with no sprint
running is briefed on what is blocked, under way or just done. When nothing is in hand there is no brief.
It takes nothing about channels or projects from the main file.

`scripts/approve.py --instance <folder>` decides its proposals; `scripts/pm_test_message.py --instance <folder> --channel=<id>` shows that a channel
takes its posts.

## Azure DevOps

An instance for an Azure DevOps project has `PM_TRACKER=azure_devops` and `AZURE_DEVOPS_PROJECT`, and its `BASE_SETTINGS` names the `.env` of the agent
that already reads Azure DevOps (`../../../P2_PM_Delivery_Steward_azdo/.env`), for its token. Nothing it takes comes from this repository's `.env`.

A project with a mapping file in `config/azure_devops/` is read with it. Any other gets its own, written in its folder
(`config/azure_devops/<project>.yaml`) the first time it starts, from `config/azure_devops_default.yaml` and the project's own work item types. States
that are not in Azure DevOps' own processes show as UNMAPPED until they are added to that file.

`scripts/export_ado_projects.py` writes the organisation's list of projects, which DEB reads every hour to make an instance for each new one.
