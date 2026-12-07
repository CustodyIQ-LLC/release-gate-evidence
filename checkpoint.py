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


def guarded(fn, *args):
    """Run a release; a database error that escapes it becomes the case's result instead of ending the suite."""
    try:
        return fn(*args)
    except sqlite3.DatabaseError as exc:
        return {"decision": "RAISED", "reason": f"{type(exc).__name__}: {exc}"}


def counted(conn, name, result, order_id="R1"):
    """Like outcome(), with the reports and receipts counted and any transaction left open shown."""
    def count(table):
        return conn.execute(f"SELECT COUNT(*) FROM {table} WHERE order_id = ?", (order_id,)).fetchone()[0]
    return {
        "case": name,
        "decision": result["decision"],
        "box": result.get("box"),
        "reason": result.get("reason"),
        "ledger": h.ledger(conn, order_id),
        "live_after": h._live(conn),
        "reports": count("reports"),
        "receipts": count("receipts"),
        "lessons": h.lessons(conn),
        "receipt": result.get("receipt"),
        "open_transaction": conn.in_transaction,
    }


def edit_prediction(conn, prediction, order_id="R1"):
    """Someone edits the filed prediction after the approval."""
    conn.execute("UPDATE predictions SET body = ? WHERE order_id = ?", (h.canonical(prediction), order_id))


MISAPPLY = ("CREATE TRIGGER live_misapplies AFTER UPDATE ON live WHEN NEW.k = 'version' AND NEW.v = 'v2' "
            "BEGIN UPDATE live SET v = 'v2-partial' WHERE k = 'version'; END")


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

    # 10. HUMAN AUTHORITY: the resulting live state was edited after approval.
    conn = system(tmp, "c10")
    prepare(conn, base_order())
    edited = base_order()
    edited["sets_live"]["version"] = "v2-unreviewed"
    h.change_order(conn, edited)
    out.append(counted(conn, "10 resulting live state changed after approval", guarded(h.release, conn, "R1", DAY)))
    conn.close()

    # 11. HUMAN AUTHORITY: the live system drifted by hand, and the expected live state was edited to match it.
    conn = system(tmp, "c11")
    prepare(conn, base_order())
    conn.execute("UPDATE live SET v = 'v1-hotfix' WHERE k = 'version'")
    edited = base_order()
    edited["expects_live"]["version"] = "v1-hotfix"
    h.change_order(conn, edited)
    out.append(counted(conn, "11 expected live state changed after approval to match a drift",
                       guarded(h.release, conn, "R1", DAY)))
    conn.close()

    # 12. HUMAN AUTHORITY: the live system applies something else, and the prediction was edited to match it.
    conn = system(tmp, "c12")
    prepare(conn, base_order())
    conn.execute(MISAPPLY)
    edit_prediction(conn, {"test": PREDICTION["test"], "live_after": {"schema_head": "0011", "version": "v2-partial"}})
    out.append(counted(conn, "12 prediction changed after approval to match a misapplied state",
                       guarded(h.release, conn, "R1", DAY)))
    conn.close()

    # 13. PREDICT, THEN VERIFY: the predicted test result was edited after approval (it fails the test check first).
    conn = system(tmp, "c13")
    prepare(conn, base_order())
    edit_prediction(conn, {"test": {"passed": 2, "failed": 1}, "live_after": PREDICTION["live_after"]})
    out.append(counted(conn, "13 predicted test result changed after approval", guarded(h.release, conn, "R1", DAY)))
    conn.close()

    # 14. HUMAN AUTHORITY: a field was added to the order after approval.
    conn = system(tmp, "c14")
    prepare(conn, base_order())
    edited = base_order()
    edited["note"] = "added after approval"
    h.change_order(conn, edited)
    out.append(counted(conn, "14 field added to the order after approval", guarded(h.release, conn, "R1", DAY)))
    conn.close()

    # 15. RECEIPTS: the receipt cannot be stored. 16: the same release is started again.
    conn = system(tmp, "c15")
    prepare(conn, base_order())
    conn.execute("CREATE TRIGGER receipts_unavailable BEFORE INSERT ON receipts "
                 "BEGIN SELECT RAISE(ABORT, 'receipt store unavailable'); END")
    out.append(counted(conn, "15 receipt cannot be stored", guarded(h.release, conn, "R1", DAY)))
    out.append(counted(conn, "16 release started again after the receipt failure", guarded(h.release, conn, "R1", DAY)))
    conn.close()

    # 17. RECEIPTS: the live system applies something else; the read-back differs from the prediction.
    conn = system(tmp, "c17")
    prepare(conn, base_order())
    conn.execute(MISAPPLY)
    out.append(counted(conn, "17 live state read back differs from the prediction", guarded(h.release, conn, "R1", DAY)))
    conn.close()

    # 18. ORDERS: a stop whose lesson cannot be written leaves no report without its lesson.
    conn = system(tmp, "c18")
    prepare(conn, base_order())
    edited = base_order()
    edited["plan"][1]["target"] = "app_v2_unreviewed"
    h.change_order(conn, edited)
    conn.execute("CREATE TRIGGER lessons_unavailable BEFORE INSERT ON lessons "
                 "BEGIN SELECT RAISE(ABORT, 'lesson store unavailable'); END")
    out.append(counted(conn, "18 stop report and lesson: the lesson cannot be written",
                       guarded(h.release, conn, "R1", DAY)))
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
