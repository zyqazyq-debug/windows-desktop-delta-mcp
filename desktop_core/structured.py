"""Typed, application-scoped reads from one control tree. No input or persistent data cache."""

from datetime import date
from decimal import Decimal
from hashlib import blake2b
import json
import re
import secrets
from time import monotonic, sleep
from typing import Any

from .recipe_desktop import (
    Review, _matching_nodes, accessible_name, confirmed_value, native_session, protected_ancestor, resolve,
)
from .recipe_spec import AppId, PageId, Provider, ReadPlan, Target

_MAX_CHARS = 65536
_MAX_VALUE = 16384
_VIEW_SECRET = secrets.token_bytes(32)


def _row_groups(nodes, selector):
    """Assign descendants to their nearest matching record. Never mix adjacent rows."""
    if selector.within and resolve(nodes, Target(**selector.within.model_dump())) is None:
        raise Review("table_container_missing")
    roots = _matching_nodes(nodes, selector)
    by_id = {n.id: n for n in nodes}
    if len(by_id) != len(nodes):
        raise Review("ambiguous_element_id")
    if any(protected_ancestor(row, by_id) for row in roots):
        raise Review("protected_control")
    groups = {n.id: [] for n in roots}
    for node in nodes:
        parent = by_id.get(node.parent_id)
        seen = {node.id}
        while parent is not None and parent.id not in seen and not parent.locator.get("protected"):
            if parent.id in groups:
                groups[parent.id].append(node)
                break
            seen.add(parent.id)
            parent = by_id.get(parent.parent_id)
    return list(groups.values())


def match_row(nodes, match, key):
    if not key.strip():
        raise Review("empty_row_key")
    matches = []
    for group in _row_groups(nodes, match.row):
        cell = resolve(group, match.key)
        if cell is None:
            raise Review("row_key_unavailable")
        if _raw(cell, "value") == key:
            matches.append(group)
    if len(matches) != 1:
        raise Review("ambiguous_row" if matches else "row_missing", len(matches))
    return matches[0]


def _typed(value, kind):
    if isinstance(value, bool):
        if kind == "boolean":
            return value
        raise Review("field_type_mismatch")
    if not isinstance(value, str):
        raise Review("field_value_unavailable")
    if len(value) > _MAX_VALUE:
        raise Review("field_too_large")
    if kind == "text":
        return value
    literal = value.strip()
    if kind == "boolean":
        if literal.casefold() in ("true", "false", "1", "0"):
            return literal.casefold() in ("true", "1")
    elif kind == "integer" and re.fullmatch(r"[+-]?[0-9]{1,16}", literal):
        number = int(literal)
        if abs(number) <= 2**53 - 1:
            return number
    elif kind == "decimal" and re.fullmatch(r"[+-]?[0-9]{1,32}(?:\.[0-9]{1,16})?", literal):
        return format(Decimal(literal), "f")  # exact JSON string, no floating-point rounding
    elif kind == "date" and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", literal):
        try:
            return date.fromisoformat(literal).isoformat()
        except ValueError:
            pass
    raise Review("field_type_mismatch")


def _raw(node, attribute):
    if attribute == "enabled":
        return node.enabled
    if attribute in ("checked", "selected"):
        state = node.locator.get(attribute)
        if type(state) is not bool:
            raise Review("control_state_unavailable")
        return state
    if attribute == "name":
        return accessible_name(node)
    return confirmed_value(node)


def _cell(nodes, field):
    node = resolve(nodes, field.target)
    if node is None:
        if field.optional:
            return None
        raise Review("field_missing")
    return _raw(node, field.attribute)


def _equals(raw, expected):
    if not expected.strip():
        raise Review("empty_identity_value")
    if isinstance(raw, bool):
        return raw == _typed(expected, "boolean")
    # Keep string identity exact, including leading zeros.
    return raw == expected


def _table_version(observation, table, groups):
    """A short-lived, keyed identifier. It contains neither a row value nor a stable record hash."""
    signature = blake2b(key=_VIEW_SECRET, digest_size=16)
    spec = table.model_dump(exclude={"offset", "limit"}, exclude_none=True)
    signature.update(json.dumps([observation.target, spec], sort_keys=True).encode())
    for group in groups:
        signature.update(b"\x00")
        for node in group:
            if not node.locator.get("protected"):
                signature.update(json.dumps([
                    node.id, node.parent_id, node.role, node.enabled, node.text, node.locator.get("name"),
                    node.locator.get("checked"), node.locator.get("selected"), node.locator.get("automation_id"),
                ]).encode())
    return signature.hexdigest()


def extract(observation, plan, parameters, expected_versions=None):
    remaining = _MAX_CHARS

    def read(node_set, field):
        nonlocal remaining
        raw = _cell(node_set, field)
        if field.equals_param and not _equals(raw, parameters[field.equals_param]):
            raise Review("field_identity_mismatch")
        value = _typed(raw, field.type) if raw is not None else None
        remaining -= len(value) if isinstance(value, str) else 1
        if remaining < 0:
            raise Review("output_too_large")
        return value

    nodes = observation.elements
    fields = {f.key: read(nodes, f) for f in plan.fields}
    tables = {}
    for table in plan.tables:
        groups = _row_groups(nodes, table.row)
        version = _table_version(observation, table, groups)
        if expected_versions and table.key in expected_versions and expected_versions[table.key] != version:
            raise Review("table_changed")
        observed = len(groups)
        keys = [col for col in table.columns if col.equals_param]
        if keys:
            groups = [
                row for row in groups
                if all(_equals(_cell(row, col), parameters[col.equals_param]) for col in keys)
            ]
            if len(groups) != 1:
                raise Review("ambiguous_row" if groups else "row_missing", len(groups))
        end = table.offset + table.limit
        tables[table.key] = {
            "version": version,
            "scope": "observed_only", "observed_rows": observed, "matched_rows": len(groups),
            "offset": table.offset, "next_offset": end if end < len(groups) else None,
            "rows": [{f.key: read(group, f) for f in table.columns} for group in groups[table.offset:end]],
        }
    return {"fields": fields, "tables": tables, "content_trust": "untrusted_observed_data"}


def stable_read(desktop, hwnd, page_id, provider, plan, parameters, timeout, guard=None, expected_versions=None):
    """Wait for two consistent typed results. Never fall back to a stale page or a guessed row."""
    deadline = monotonic() + timeout
    previous = None
    while True:
        try:
            _, observation, current = desktop.snapshot(hwnd, provider, deadline - monotonic())
            if current != page_id:
                raise Review("page_changed")
            if guard:
                guard(observation, current)
            result = extract(observation, plan, parameters, expected_versions)
            if result == previous:
                return result
            previous = result
        except Review as exc:
            if exc.reason not in {
                "provider_not_ready", "field_identity_mismatch", "field_missing", "row_missing",
                "field_value_unavailable", "field_type_mismatch", "control_state_unavailable",
            } or monotonic() >= deadline:
                raise
            previous = None
        left = deadline - monotonic()
        if left <= 0:
            raise Review("fields_not_settled")
        sleep(min(0.1, left))


def read_fields(
    hwnd: int, pid: int, app_id: AppId, page_id: PageId, plan: ReadPlan, provider: Provider = "uia",
    parameters: dict[str, str] | None = None, timeout_ms: int = 3000,
    expected_versions: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Read selected fields and observed table rows twice without scrolling. Results are returned only to this caller.

    Use recipe_context for the exact app and page. Set equals_param on identifiers for an exact match.
    For offset > 0 pass expected_versions keyed by table name from the first response. Restart if table_changed.
    Only accessible rows are counted. Decimals preserve precision as text.
    """
    import pywintypes

    parameters = parameters or {}
    versions = expected_versions or {}
    if (set(versions) - {t.key for t in plan.tables}
            or any(t.offset and t.key not in versions for t in plan.tables)
            or any(not re.fullmatch("[0-9a-f]{32}", value) for value in versions.values())):
        raise ValueError("invalid_or_missing_table_version")
    if not 100 <= timeout_ms <= 10000 or set(parameters) != plan.parameter_names():
        raise ValueError("invalid_field_parameters_or_timeout")
    if any(len(value) > _MAX_VALUE or "\x00" in value or not value.strip() for value in parameters.values()):
        raise ValueError("invalid_identity_value")
    try:
        with native_session(pid) as desktop:
            if desktop.app_id != app_id:
                raise Review("application_mismatch")
            output = stable_read(desktop, hwnd, page_id, provider, plan, parameters, timeout_ms / 1000,
                                 expected_versions=versions)
        return {"status": "read", "app_id": app_id, "page_id": page_id, "output": output}
    except Review as exc:
        return {"status": "unavailable", "reason": exc.reason,
                **({"matching_count": exc.count} if exc.count is not None else {})}
    except (OSError, pywintypes.error, OverflowError):
        return {"status": "unavailable", "reason": "target_window_unavailable"}
