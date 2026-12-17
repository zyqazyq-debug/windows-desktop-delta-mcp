"""Small, read-only views over local receipts. Never surface field values or UI evidence in history."""

import json


def history(db, recipe_id, offset, limit):
    # A previous database has no timestamps. Such rows still count; they do not bias latency.
    summary = {
        "runs": 0, "verified": 0, "already_satisfied": 0, "needs_review": 0, "running": 0,
        "other": 0, "average_ms": None, "last_success_ms": None, "last_started_ms": None,
    }
    result = {"status": "ok", "summary": summary, "failures": [], "recent": [], "next_offset": None,
              "content_trust": "untrusted_observed_data"}
    if db is None:
        return result
    db.execute("BEGIN")
    condition = "WHERE json_extract(receipt,'$.recipe_id')=?" if recipe_id else ""
    params = (recipe_id,) if recipe_id else ()
    grouped = db.execute(f"""
        SELECT json_extract(receipt,'$.status') AS status, count(*) AS total,
            sum(json_extract(receipt,'$.elapsed_ms')) AS elapsed,
            count(json_extract(receipt,'$.elapsed_ms')) AS timed,
            max(json_extract(receipt,'$.started_ms')) AS started,
            max(json_extract(receipt,'$.finished_ms')) AS finished
        FROM runs {condition} GROUP BY status""", params)
    elapsed = timed = 0
    for row in grouped:
        group = row["status"] if row["status"] in {
            "verified", "already_satisfied", "needs_review", "running"} else "other"
        summary["runs"] += row["total"]
        summary[group] += row["total"]
        if row["started"] is not None:
            summary["last_started_ms"] = max(summary["last_started_ms"] or 0, row["started"])
        if group == "verified":
            summary["last_success_ms"] = row["finished"]
        if group != "running":
            timed += row["timed"]
            elapsed += row["elapsed"] or 0
    summary["average_ms"] = round(elapsed / timed) if timed else None
    result["failures"] = [dict(item) for item in db.execute(f"""
        SELECT json_extract(receipt,'$.reason') AS reason, count(*) AS count FROM runs {condition}
        {"AND" if condition else "WHERE"} json_extract(receipt,'$.status')='needs_review'
        GROUP BY reason ORDER BY count DESC,reason LIMIT 10""", params)]
    rows = db.execute(f"""
        SELECT r.request_id,r.receipt,p.name,json_extract(p.definition,'$.source') AS source
        FROM runs r LEFT JOIN recipes p ON p.id=json_extract(r.receipt,'$.recipe_id')
        {condition} ORDER BY r.rowid DESC LIMIT ? OFFSET ?""", (*params, limit, offset))
    for row in rows:
        receipt = json.loads(row["receipt"])
        item = {key: receipt[key] for key in (
            "recipe_id", "operation", "status", "reason", "step", "phase", "steps_verified", "started_ms",
            "finished_ms", "elapsed_ms", "variant_task_key", "variant_page_id",
        ) if key in receipt}
        item.update(request_id=row["request_id"], name=row["name"], source=row["source"])
        if receipt.get("branch_choices"):
            item["path"] = [step["case"] for step in receipt["branch_choices"]]
        result["recent"].append(item)
    if summary["runs"] > offset + limit:
        result["next_offset"] = offset + limit
    return result
