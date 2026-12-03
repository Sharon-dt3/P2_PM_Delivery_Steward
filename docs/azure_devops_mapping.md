# The Azure DevOps mapping file

P2 reads an Azure DevOps project through **one mapping file for that project**. The file says how that project's states, work item types, sprints and fields become P2's. It is used only when `PM_TRACKER=azure_devops`, holds no secret, and is never written to by P2.

## Where it lives

- Folder: `config/azure_devops/` (move it with `PM_AZURE_DEVOPS_MAPPING_DIR`).
- Name: the project's name in lower case, every run of other characters as one dash, then `.yaml`. `Field Service Portal` is `field-service-portal.yaml`.
- One file for each name in `AZURE_DEVOPS_PROJECT` (a comma-separated list). The loader reads exactly those files.
- The file repeats the project's name in `project:`, and the loader checks it matches, so a copied file cannot silently describe the wrong project.

## The format

```yaml
project: Field Service Portal          # required: the name exactly as in AZURE_DEVOPS_PROJECT
id_prefix: FSP                         # required: P2 writes an item as FSP-1234
work_types: ["User Story", "Task", "Bug"]   # required: the work item types read as items
statuses:                              # required: Azure DevOps state names -> P2's five statuses
  backlog: ["New", "Approved"]
  in_progress: ["Active", "Committed"]
  in_review: ["Resolved"]
  blocked: ["Blocked"]
  done: ["Closed", "Done"]
sprints:                               # optional
  no_sprint: ["Field Service Portal"]  # iteration paths that mean "in no sprint" (default: the project's own name)
  depth: 10                            # how many levels of the iteration tree to read (default 10, 1 to 20)
attributes:                            # required: the PRD's 15 attributes (Appendix B), all of them
  task_id: {kind: field, field: System.Id}
  estimated_effort: {kind: field, field: Microsoft.VSTS.Scheduling.OriginalEstimate, unit: hours}
  feature_name: {kind: item-model}
  variance: {kind: calculated}
  variance_reason: {kind: no-source}
  # ... the other ten, see config/azure_devops/field-service-portal.yaml
```

| Setting | Rule |
|---|---|
| `project` | Required. Names the project this file is for. |
| `id_prefix` | Required. Capital letters and digits, 2 to 10 characters, starting with a letter. No two projects read together may share one. Azure DevOps ids are bare numbers; the prefix gives P2 the `KEY-123` shape every other tracker has, so ids are found in commit messages, chat and records without any other change. |
| `work_types` | Required. At least one. Types not listed (Epic, Feature) give structure and are not items. |
| `statuses` | Required. Keys must be P2's statuses: `backlog`, `in_progress`, `blocked`, `in_review`, `done`. Matching ignores case and spaces around a name and nothing else. A name may sit under one status only. |
| `sprints.no_sprint` | Optional. An item whose iteration path is listed is in no sprint. |
| `sprints.depth` | Optional. A whole number from 1 to 20. |
| `attributes` | Required. All 15 names, no others. Each has a `kind` (below). |

### Attribute kinds

| `kind` | Meaning | `field:` |
|---|---|---|
| `field` | Read from this Azure DevOps field, by its reference name (`System.State`) | required |
| `item-model` | Belongs to the item model (LR-12), which does not exist yet; named so it is not lost | not allowed |
| `calculated` | Worked out from other attributes, never read | not allowed |
| `no-source` | No source has been named yet | not allowed |

### How the calculated attributes are worked out

`pm.adapters.azure_devops_attributes.resolve_attributes` resolves all 15 attributes of one work item. Each comes back with its value, where it came from, and a reason when it has no value.

| Attribute | Rule (PRD Appendix B) |
|---|---|
| `effort_at_completion` | actual effort + effort to complete. Never taken from a pasted column. |
| `variance` | effort at completion − estimated effort. One sign convention (G-10): over the estimate is positive. |
| `capacity` | Never from the work item. It comes from configuration per person per sprint, labelled (LR-21), and is passed in; absent until that configuration exists. |

A figure whose inputs are not all there is **"cannot compute"**, naming what is missing. It is never made from zeros: a task with no logged time has no effort at completion. A zero that was actually written (nothing left to do) is a value. Every effort figure carries its unit (below).

### Units (G-46): every effort figure is labelled

Whether effort is counted in hours or in story points differs project by project, so it is never assumed. The three effort attributes (`estimated_effort`, `actual_effort`, `effort_to_complete`) must each say their `unit`, `hours` or `points`, when they are read from a field, and no other attribute may.

```yaml
estimated_effort:   {kind: field, field: Microsoft.VSTS.Scheduling.StoryPoints, unit: points}     # a project that estimates in points
actual_effort:      {kind: field, field: Microsoft.VSTS.Scheduling.CompletedWork, unit: hours}   # Azure DevOps' time fields are hours
```

- A resolved effort figure carries its unit, and so does a figure calculated from effort (it takes the unit of what it is made from).
- **Effort in two units is never added or compared.** Variance of an estimate in points against effort at completion in hours is "cannot compute: effort at completion is in hours but estimated effort is in points".
- Capacity from configuration (LR-21) is passed in as an amount with its unit, never as a bare number.
- An effort attribute with no source in a project (for example no logged time) is marked `kind: no-source` and has no unit.

P2 uses `task_id`, `task_description` (the title), `assigned_to`, `status` and `sprint_no` today. The rest are recorded for the item model. The check script counts how many items carry each field, so a misnamed one is visible. A field name that does not exist in the project does not stop P2 reading.

## The rule for states (the Jira rule, G-32)

A state that is not listed under `statuses` is **never guessed**. P2 passes it on exactly as Azure DevOps spells it, and the snapshot shows it as `UNMAPPED` with that raw value. It is not filed under the nearest status, and Azure DevOps' own state categories are not used to guess. The same table is applied to an item's history.

## What the loader refuses, and how

A bad file stops the tracker from starting, with a message that names the file and what to fix. Nothing is read from Azure DevOps first.

- not valid YAML, or not a table of settings
- a setting that is not one of `project`, `id_prefix`, `work_types`, `statuses`, `sprints`, `attributes` (this catches a misspelt key)
- a missing or blank `project`; a `project` that is not the one the file is named for
- a missing or badly shaped `id_prefix`; two projects sharing one
- missing or empty `work_types`
- a missing `statuses` table, a status P2 does not have, a name under two statuses
- a `sprints` section with another setting, a `no_sprint` that is not a list of paths, a `depth` outside 1 to 20
- attributes missing or not among the 15, an attribute without a `kind`, a `field` kind without a `field`, any other kind with one
- an effort attribute read from a field with no `unit`, or a unit other than `hours` or `points`; a `unit` on any other attribute
- a project in `AZURE_DEVOPS_PROJECT` with no file (the message gives the path it expected)

## Checking a file against the real project

`scripts/check_azure_devops_tracker.py` reads the real project, read-only, and for each project lists every state in use and whether the table maps it, the sprints, how many items carry each attribute's field, and what rebuilding a morning state costs in requests. Run it before relying on a new or edited file.

Tests: `tests/unit/test_azure_devops_mapping.py` (the loader) and `tests/unit/test_azure_devops_tracker.py` (reading with two projects of different shapes).
