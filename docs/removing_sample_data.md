# Removing the sample data from a real P2

P2 was built on a seeded sample project. A P2 that now reads Jira or Azure DevOps must not show any of it.

**In code.** With `PM_TRACKER=jira` or `azure_devops` a project snapshot reads no commits, promises or chat messages: this repo's stand-ins for them hold only
sample ones (`pm.state.snapshot.build_current_snapshot`).

**In the data.** `scripts/remove_sample_data.py` shows what it would remove and keep, and with `--apply --as WHO` backs up the database and risk log and then
removes it (`pm.sample_cleanup` says exactly what). The kept risks go to a new file, `data/risk_log_<tracker>.csv`, named in `.env` as `PM_RISK_LOG_CSV`; the
old file is not touched. Restart the scheduler, the card API and the approval page afterwards, or they keep using the old file.

Not removed: the audit trail, decided proposals, the record of what was sent, and older copies of the database under `data/` that nothing reads.

The chat part of the briefs is not sample data: it is what people wrote in the Teams channel. A tracker or risk batch proposed from chat still waits for a person
(`PM_CHANNEL_BATCHES=0` turns those proposals off).
