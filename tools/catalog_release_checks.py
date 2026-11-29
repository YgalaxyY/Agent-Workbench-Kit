"""Release checks for catalog ingestion, run against an isolated cache."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import agent_context as catalog
import studio


NOW = "2026-11-29T18:00:00+00:00"
CARD = "AUTO-40c2c54a4c6490e8e3"
EXTRA = "operations"
MARKER = "example-untrusted-payload"


def upstream(title):
    return {
        "schema": 1,
        "updated_at": NOW,
        "resources": [{"id": CARD, "title": title, "section": "prog", "details": MARKER}],
        "tasks": [
            {"id": topic, "steps": [{"resources": [CARD] if topic == "code" else []}]}
            for topic in sorted(catalog.TASKS)
        ],
    }


def evaluate_case(items, incoming, network_error=None):
    with TemporaryDirectory() as folder:
        root = Path(folder).resolve()
        cache = root / "cache.json"
        fallback = catalog.project(catalog.canonical(upstream("Previous snapshot")), items, NOW)
        cache.write_bytes(catalog.canonical(fallback))
        before = cache.read_bytes()
        with patch.multiple(catalog, ROOT=root, CACHE=cache, SNAPSHOT=root / "bundled.json"), \
                patch.object(catalog, "download", return_value=catalog.canonical(incoming), side_effect=network_error):
            result, state, errors = catalog.choose_snapshot(items, refresh=True)
            if result is not None:
                reread_ok = catalog.load_projection(cache, items) == result
            else:
                reread_ok = False
        row = result["resources"][0] if result and result["resources"] else {}
        raw = cache.read_bytes()
        return {
            "state": state,
            "title": row.get("title"),
            "topics": row.get("topics"),
            "refresh_error": errors.get("refresh"),
            "cache_preserved": before == raw,
            "raw_details_absent": MARKER.encode() not in raw,
            "disk_matches_view": reread_ok,
        }


def checks():
    items = studio.read_json(catalog.CATALOG)
    extension = upstream("Updated snapshot")
    extension["tasks"].append({"id": EXTRA, "steps": [{"resources": [CARD]}]})
    bad_reference = upstream("Invalid snapshot")
    bad_reference["tasks"].append({"id": EXTRA, "steps": [{"resources": ["BMC-9998"]}]})
    missing_route = upstream("Incomplete snapshot")
    missing_route["tasks"].pop()
    future_schema = upstream("Future schema")
    future_schema["schema"] = 2
    reference_ok = {
        "state": "refreshed", "title": "Updated snapshot", "topics": ["code"],
        "refresh_error": None, "cache_preserved": False,
        "raw_details_absent": True, "disk_matches_view": True,
    }
    fallback = {
        "state": "cached", "title": "Previous snapshot", "topics": ["code"],
        "refresh_error": "ValueError", "cache_preserved": True,
        "raw_details_absent": True, "disk_matches_view": True,
    }
    tests = [
        ("new-route", extension, None, reference_ok),
        ("timeout", upstream("Updated snapshot"), TimeoutError(), {**fallback, "refresh_error": "TimeoutError"}),
        ("dangling-reference", bad_reference, None, fallback),
        ("missing-required-route", missing_route, None, fallback),
        ("unknown-schema", future_schema, None, fallback),
    ]
    outcomes = []
    for key, fixture, failure, expected in tests:
        observed = evaluate_case(items, fixture, failure)
        outcomes.append({"id": key, "passed": observed == expected, "observed": observed, "expected": expected})
    return outcomes


if __name__ == "__main__":
    outcomes = checks()
    print(json.dumps(outcomes, ensure_ascii=False, indent=2))
    raise SystemExit(0 if all(item["passed"] for item in outcomes) else 2)
