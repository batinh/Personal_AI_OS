"""Merge a settings form without overwriting newer changes made elsewhere."""

from typing import Any, NamedTuple


class MergeResult(NamedTuple):
    changes: dict[str, Any]
    conflicts: list[str]


def _normalize(value: Any) -> Any:
    # Browsers submit textareas with CRLF line endings.
    return value.replace("\r\n", "\n").strip() if isinstance(value, str) else value


def merge_form(loaded: dict, submitted: dict, current: dict) -> MergeResult:
    """Keep only fields the user edited since the page was loaded.

    A field is a conflict when the user edited it and it also changed elsewhere in the
    meantime. Conflicting fields are reported and left as they are now.
    """
    changes, conflicts = {}, []
    for name, value in submitted.items():
        base, now, new = (
            _normalize(x) for x in (loaded.get(name), current.get(name), value)
        )
        if new == base or new == now:
            continue
        if now != base:
            conflicts.append(name)
        else:
            changes[name] = value
    return MergeResult(changes, conflicts)
