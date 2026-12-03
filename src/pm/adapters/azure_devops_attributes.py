"""The PRD's 15 attributes of a work item (Appendix B), resolved from one Azure DevOps work item by the project's mapping file.

Every attribute comes back as a `Resolved`: its value, where the value came from, and, when there is no value, why. Nothing is guessed and nothing is zero-filled.

  field        read from the Azure DevOps field the mapping file names (the id from the work item itself, the status through the state table)
  calculated   worked out here, from the others, as the PRD defines it:
                 effort at completion = actual effort + effort to complete        ("never taken from a pasted column")
                 variance             = effort at completion - estimated effort   (one sign convention, G-10: over the estimate is positive)
               a figure whose inputs are not all there is "cannot compute", not a figure made from zeros: a task with no logged time has no effort at completion
  capacity     comes from configuration per person per sprint, labelled (LR-21), never from the work item; it is passed in, and absent until that configuration exists
  item-model   belongs to the item model (LR-12), which does not exist yet
  no-source    nothing supplies it today (Variance Reason, LR-48)

Every effort figure carries its unit, hours or points (G-46). The unit of the three effort attributes is set per project in its mapping file, never assumed; a calculated
figure takes the unit of what it is made from, and effort in two units is never added or compared: it is "cannot compute", with both units named.
"""

from __future__ import annotations

import operator
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from pm.adapters.azure_devops_mapping import (
    ATTRIBUTES,
    CALCULATED,
    FIELD,
    ITEM_MODEL,
    NO_SOURCE,
    UNITS,
    AzureDevOpsError,
    AzureDevOpsMapping,
)

CONFIGURATION = "configuration (LR-21)"
CALCULATED_HERE = "calculated"
ITEM_MODEL_SOURCE = "item model (LR-12)"
NO_SOURCE_LABEL = "no source (LR-48)"


@dataclass(frozen=True)
class Resolved:
    value: object | None
    source: str  # the Azure DevOps field, or what else supplies it
    reason: str | None = None  # why there is no value, or a note on the value (a state the table does not list)
    unit: str | None = None  # hours or points, for an amount of effort and for what is calculated from effort; None for everything else


@dataclass(frozen=True)
class Quantity:
    """An amount with its unit, for what comes from outside the work item (a person's capacity from configuration)."""

    value: float
    unit: str

    def __post_init__(self) -> None:
        if self.unit not in UNITS:
            raise AzureDevOpsError(f"a quantity is in {' or '.join(UNITS)}, not {self.unit!r}")


def person_of(value: Any) -> tuple[str, str] | None:
    """(id, name) of an Azure DevOps identity: the sign-in address is the id. A bare "Name <address>" string is read too; anything else names nobody."""
    if isinstance(value, dict):
        identity = value.get("uniqueName") or value.get("descriptor") or value.get("displayName")
        return (str(identity), str(value.get("displayName") or identity)) if identity else None
    if isinstance(value, str) and value.strip():
        address = re.search(r"<([^>]+)>", value)
        name = value.split("<")[0].strip()
        identity = address.group(1) if address else value.strip()
        return identity, name or identity
    return None


def _read(mapping: AzureDevOpsMapping, attribute: str, fields: dict[str, Any]) -> Resolved:
    name = mapping.field_of(attribute)
    unit = mapping.attributes[attribute].unit  # set for the three effort attributes
    raw = fields.get(name)
    if raw in (None, "", []):
        return Resolved(None, name, "this work item has no value in it", unit)
    if attribute == "status":
        state = str(raw)
        known = mapping.statuses.is_mapped(state)
        return Resolved(mapping.statuses.apply(state), name, None if known else "UNMAPPED: the mapping file does not list this state")
    if attribute == "assigned_to":
        return Resolved((person_of(raw) or (None,))[0], name)
    if attribute == "sprint_no":
        return Resolved(mapping.sprint_of(str(raw)), name)
    if unit is not None:
        return Resolved(float(raw), name, unit=unit)
    return Resolved(raw, name)


def _combine(how: Callable[[float, float], float], first: tuple[str, Resolved], second: tuple[str, Resolved]) -> Resolved:
    """A figure made from two others: cannot compute when either is missing, or when they are not in the same unit; otherwise in their unit."""
    (first_label, first_value), (second_label, second_value) = first, second
    missing = [label.replace("_", " ") for label, found in (first, second) if found.value is None]
    if missing:
        return Resolved(None, CALCULATED_HERE, f"cannot compute: needs {', '.join(missing)}")
    if first_value.unit != second_value.unit:
        return Resolved(None, CALCULATED_HERE, f"cannot compute: {first_label.replace('_', ' ')} is in {first_value.unit} but {second_label.replace('_', ' ')} is in {second_value.unit}")
    return Resolved(how(first_value.value, second_value.value), CALCULATED_HERE, unit=first_value.unit)


def _effort_at_completion(done: dict[str, Resolved]) -> Resolved:
    return _combine(operator.add, ("actual_effort", done["actual_effort"]), ("effort_to_complete", done["effort_to_complete"]))


def _variance(done: dict[str, Resolved]) -> Resolved:
    return _combine(operator.sub, ("effort_at_completion", done["effort_at_completion"]), ("estimated_effort", done["estimated_effort"]))


def resolve_attributes(mapping: AzureDevOpsMapping, raw: dict[str, Any], *, capacity: Quantity | None = None) -> dict[str, Resolved]:
    """All 15 attributes of one work item (as Azure DevOps returns it, with `id` and `fields`). `capacity` is the person's capacity for the item's sprint from
    configuration, with its unit, when there is any."""
    if capacity is not None and not isinstance(capacity, Quantity):
        raise AzureDevOpsError(f"capacity must be a Quantity, an amount with its unit ({' or '.join(UNITS)}), never a bare number whose unit would be guessed")
    fields = {**raw["fields"], "System.Id": raw["id"]}  # the id sits beside the fields in a work item, not among them
    done: dict[str, Resolved] = {}
    for attribute in ATTRIBUTES:  # the field attributes first: the calculated ones are made from them
        if mapping.attributes[attribute].kind == FIELD:
            done[attribute] = _read(mapping, attribute, fields)
    for attribute in ATTRIBUTES:
        kind = mapping.attributes[attribute].kind
        if kind == ITEM_MODEL:
            done[attribute] = Resolved(None, ITEM_MODEL_SOURCE, "needs the item model")
        elif kind == NO_SOURCE:
            done[attribute] = Resolved(None, NO_SOURCE_LABEL, "nothing supplies this today")
        elif kind == CALCULATED:
            done[attribute] = _calculate(attribute, done, capacity)
    return {attribute: done[attribute] for attribute in ATTRIBUTES}


def _calculate(attribute: str, done: dict[str, Resolved], capacity: Quantity | None) -> Resolved:
    if attribute == "effort_at_completion":
        return _effort_at_completion(done)
    if attribute == "variance":  # needs the effort at completion, which comes first in the list of attributes
        return _variance(done)
    if attribute == "capacity":
        if capacity is None:
            return Resolved(None, CONFIGURATION, "no capacity is configured for this person and sprint")
        return Resolved(capacity.value, CONFIGURATION, unit=capacity.unit)
    raise AzureDevOpsError(f"the mapping marks {attribute} as calculated, and only effort_at_completion, variance and capacity are")
