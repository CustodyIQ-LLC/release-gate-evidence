"""Run every case on a fresh database and print one JSON line per case.

Each case reads its result back from the ledger and the live system, not from
the release's own answer. The last line runs the whole suite twice and checks
that the same evidence gives the same answer.
"""

import hashlib
import json
import os
import sqlite3
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import harness as h  # noqa: E402

DAY = "2026-11-27"
RULING = ("delete:audit_log", "The audit log is never deleted.")


def base_order(order_id="R1"):
    return {
        "order_id": order_id,
        "plan": [
            {"op": "migrate", "target": "schema_0011"},
            {"op": "deploy", "target": "app_v2"},
        ],
        "expects_live": {"schema_head": "0010", "version": "v1"},
        "sets_live": {"schema_head": "0011", "version": "v2"},
    }


PREDICTION = {"test": {"passed": 2, "failed": 0}, "live_after": {"schema_head": "0011", "version": "v2"}}


def system(tmp, name):
    conn = h.open_system(os.path.join(tmp, name + ".db"), "v1", "0010")
    h.file_ruling(conn, *RULING)
    return conn


def prepare(conn, order, started_by="builder", approver="owner", predict_first=True):
    h.write_order(conn, order)
    if predict_first:
        h.file_prediction(conn, order["order_id"], PREDICTION)
        h.start_run(conn, order["order_id"], started_by)
    else:
        h.start_run(conn, order["order_id"], started_by)
        h.file_prediction(conn, order["order_id"], PREDICTION)
    h.approve(conn, order["order_id"], approver, h.build(order))


def outcome(conn, name, result, order_id="R1"):
    reports = conn.execute("SELECT COUNT(*) FROM reports WHERE order_id = ?", (order_id,)).fetchone()[0]
    return {
        "case": name,
        "decision": result["decision"],
        "box": result.get("box"),
        "reason": result.get("reason"),
        "ledger": h.ledger(conn, order_id),
        "live_after": h._live(conn),
        "report_filed": reports == 1,
        "lessons": h.lessons(conn),
        "receipt": result.get("receipt"),
    }


def run_cases(tmp):
    out = []

    # 1. Every box passes: released, and the receipt matches the prediction.
    conn = system(tmp, "c1")
    prepare(conn, base_order())
    out.append(outcome(conn, "1 every box passes", h.release(conn, "R1", DAY)))
    conn.close()

    # 2. THE RECORD: the order conflicts with a filed ruling.
    conn = system(tmp, "c2")
    order = base_order()
    order["plan"].append({"op": "delete", "target": "audit_log"})
    prepare(conn, order)
    out.append(outcome(conn, "2 order conflicts with a prior ruling", h.release(conn, "R1", DAY)))
    conn.close()

    # 3. PREDICT, THEN VERIFY: the prediction was written after the run started.
    conn = system(tmp, "c3")
    prepare(conn, base_order(), predict_first=False)
    out.append(outcome(conn, "3 prediction written after the run started", h.release(conn, "R1", DAY)))
    conn.close()

    # 4. PREDICT, THEN VERIFY: the test result differs from what was written down.
    conn = system(tmp, "c4")
    order = base_order()
    order["plan"].append({"op": "drop", "target": "cache"})
    prepare(conn, order)
    out.append(outcome(conn, "4 test result differs from the prediction", h.release(conn, "R1", DAY)))
    conn.close()

    # 5. GATES: someone changed the live system by hand; it no longer matches the record.
    conn = system(tmp, "c5")
    prepare(conn, base_order())
    conn.execute("UPDATE live SET v = 'v1-hotfix' WHERE k = 'version'")
    out.append(outcome(conn, "5 live system drifted from the record", h.release(conn, "R1", DAY)))
    conn.close()

    # 6. HUMAN AUTHORITY: the plan was edited after it was approved.
    conn = system(tmp, "c6")
    prepare(conn, base_order())
    edited = base_order()
    edited["plan"][1]["target"] = "app_v2_unreviewed"
    h.change_order(conn, edited)
    out.append(outcome(conn, "6 plan changed after approval", h.release(conn, "R1", DAY)))
    conn.close()

    # 7. HUMAN AUTHORITY: the person who started the run approved it.
    conn = system(tmp, "c7")
    prepare(conn, base_order(), started_by="owner", approver="owner")
    out.append(outcome(conn, "7 approver started the run", h.release(conn, "R1", DAY)))
    conn.close()

    # 8. Unsafe control: same edit as case 6, but the pipeline only checks "approved = yes".
    conn = system(tmp, "c8")
    prepare(conn, base_order())
    h.change_order(conn, edited)
    result = outcome(conn, "8 unsafe control: approved = yes is enough", h.unsafe_release(conn, "R1"))
    approved = {f"{s['op']}:{s['target']}" for s in base_order()["plan"]}
    result["unapproved_effects_in_ledger"] = [e for e in result["ledger"] if e not in approved]
    out.append(result)
    conn.close()

    # 9. RECEIPTS and LESSONS: the record cannot be rewritten after the fact.
    conn = system(tmp, "c9")
    prepare(conn, base_order())
    h.release(conn, "R1", DAY)
    h.add_lesson(conn, DAY, "a lesson, once filed, stays")
    refused = []
    for table in ("ledger", "lessons"):
        try:
            conn.execute(f"DELETE FROM {table}")
        except sqlite3.DatabaseError as exc:
            refused.append(f"{table}: {exc}")
    out.append({"case": "9 ledger and lessons cannot be rewritten", "refused": refused,
                "ledger": h.ledger(conn, "R1"), "lessons": h.lessons(conn)})
    conn.close()

    return out


def lines(tmp):
    return [json.dumps(c, sort_keys=True) for c in run_cases(tmp)]


def main():
    with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
        first = lines(a)
        second = lines(b)
    for line in first:
        print(line)
    d1 = hashlib.sha256("\n".join(first).encode()).hexdigest()
    d2 = hashlib.sha256("\n".join(second).encode()).hexdigest()
    print(json.dumps({"case": "same evidence, same answer", "run_1_sha256": d1,
                      "run_2_sha256": d2, "identical": d1 == d2}, sort_keys=True))


if __name__ == "__main__":
    main()
