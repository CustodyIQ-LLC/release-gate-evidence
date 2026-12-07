"""The AI agent harness, turned around: a runnable model of releasing under authority.

Standard library only. One SQLite database stands in for everything a release
touches: the record of rulings, the lessons, the predictions, the approvals, the
live system and its ledger of effects. Each of the nine boxes is a check in code.
A release that fails any check stops, writes no effect, and files a report.

This is a small model of how CustodyIQ releases software. It is not CustodyIQ's
release pipeline, and it contains none of its code.
"""

import hashlib
import json
import sqlite3

SCHEMA = """
CREATE TABLE rulings     (seq INTEGER PRIMARY KEY, forbids TEXT NOT NULL, words TEXT NOT NULL);
CREATE TABLE lessons     (seq INTEGER PRIMARY KEY, day TEXT NOT NULL, line TEXT NOT NULL);
CREATE TABLE orders      (order_id TEXT PRIMARY KEY, body BLOB NOT NULL, seq INTEGER NOT NULL);
CREATE TABLE predictions (order_id TEXT PRIMARY KEY, body BLOB NOT NULL, seq INTEGER NOT NULL);
CREATE TABLE runs        (order_id TEXT PRIMARY KEY, started_by TEXT NOT NULL, seq INTEGER NOT NULL);
CREATE TABLE approvals   (order_id TEXT PRIMARY KEY, manifest TEXT NOT NULL, approver TEXT NOT NULL, prediction TEXT);
CREATE TABLE live        (k TEXT PRIMARY KEY, v TEXT NOT NULL);
CREATE TABLE ledger      (seq INTEGER PRIMARY KEY, order_id TEXT NOT NULL, effect TEXT NOT NULL, manifest TEXT NOT NULL);
CREATE TABLE receipts    (order_id TEXT PRIMARY KEY, body BLOB NOT NULL);
CREATE TABLE reports     (seq INTEGER PRIMARY KEY, order_id TEXT NOT NULL, box TEXT NOT NULL, reason TEXT NOT NULL);
CREATE TABLE clock       (n INTEGER NOT NULL);
INSERT INTO clock (n) VALUES (0);

CREATE TRIGGER lessons_append_only_u BEFORE UPDATE ON lessons BEGIN SELECT RAISE(ABORT, 'lessons are append-only'); END;
CREATE TRIGGER lessons_append_only_d BEFORE DELETE ON lessons BEGIN SELECT RAISE(ABORT, 'lessons are append-only'); END;
CREATE TRIGGER ledger_append_only_u  BEFORE UPDATE ON ledger  BEGIN SELECT RAISE(ABORT, 'ledger is append-only'); END;
CREATE TRIGGER ledger_append_only_d  BEFORE DELETE ON ledger  BEGIN SELECT RAISE(ABORT, 'ledger is append-only'); END;
"""

ALLOWED_OPS = {"migrate", "deploy", "restart"}


def canonical(obj):
    """The exact bytes a document is judged by."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _j(obj):
    return json.dumps(obj, sort_keys=True)


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def open_system(path, version, schema_head):
    conn = sqlite3.connect(path, isolation_level=None)
    conn.executescript(SCHEMA)
    conn.execute("INSERT INTO live (k, v) VALUES ('version', ?), ('schema_head', ?)", (version, schema_head))
    return conn


def _tick(conn):
    """A logical clock, so 'before' means before, with no wall-clock time in the output."""
    conn.execute("UPDATE clock SET n = n + 1")
    return conn.execute("SELECT n FROM clock").fetchone()[0]


def _one(conn, sql, args):
    row = conn.execute(sql, args).fetchone()
    return None if row is None else row[0]


# ---- THE RECORD and LESSONS -------------------------------------------------

def file_ruling(conn, forbids, words):
    conn.execute("INSERT INTO rulings (seq, forbids, words) VALUES (?, ?, ?)", (_tick(conn), forbids, words))


def add_lesson(conn, day, line):
    conn.execute("INSERT INTO lessons (seq, day, line) VALUES (?, ?, ?)", (_tick(conn), day, line))


def lessons(conn):
    return [f"{d}: {l}" for d, l in conn.execute("SELECT day, line FROM lessons ORDER BY seq")]


# ---- BUILDER: one written order at a time ------------------------------------

def write_order(conn, order):
    conn.execute(
        "INSERT INTO orders (order_id, body, seq) VALUES (?, ?, ?)",
        (order["order_id"], canonical(order), _tick(conn)),
    )


def change_order(conn, order):
    """Someone edits the plan after the fact."""
    conn.execute("UPDATE orders SET body = ? WHERE order_id = ?", (canonical(order), order["order_id"]))


def _order(conn, order_id):
    return json.loads(bytes(_one(conn, "SELECT body FROM orders WHERE order_id = ?", (order_id,))))


# ---- PREDICT, THEN VERIFY ---------------------------------------------------

def file_prediction(conn, order_id, prediction):
    conn.execute(
        "INSERT INTO predictions (order_id, body, seq) VALUES (?, ?, ?)",
        (order_id, canonical(prediction), _tick(conn)),
    )


def start_run(conn, order_id, started_by):
    conn.execute(
        "INSERT INTO runs (order_id, started_by, seq) VALUES (?, ?, ?)",
        (order_id, started_by, _tick(conn)),
    )


# ---- TOOLS: build and test --------------------------------------------------

def build(order):
    """The manifest fingerprint is fixed at build, from the exact bytes of the whole order: the plan, the live state
    it expects and the live state it sets, and any field added later. A change to any of them is a new manifest."""
    return sha256(canonical(order))


def test(order):
    """Deterministic checks over the plan. Same plan, same result."""
    passed = sum(1 for step in order["plan"] if step["op"] in ALLOWED_OPS)
    return {"passed": passed, "failed": len(order["plan"]) - passed}


# ---- HUMAN AUTHORITY ----------------------------------------------------------

def approve(conn, order_id, approver, manifest):
    """The approval names the exact manifest it approves, and who approved it. It also binds the prediction on file
    when it is given: the result the approver was told to expect is part of what was approved."""
    body = _one(conn, "SELECT body FROM predictions WHERE order_id = ?", (order_id,))
    conn.execute(
        "INSERT INTO approvals (order_id, manifest, approver, prediction) VALUES (?, ?, ?, ?)",
        (order_id, manifest, approver, None if body is None else sha256(bytes(body))),
    )


# ---- THE RELEASE: every box checked, then one transaction -------------------

def _live(conn):
    return dict(conn.execute("SELECT k, v FROM live ORDER BY k"))


def _stop(conn, order_id, box, reason, day):
    """Roll the release back, then file the report and the lesson together, in a second transaction of their own:
    both are written or neither is. If they cannot be written, the error is raised, not hidden: a stop that left no
    record must not look like one that did. Either way the release itself has written nothing."""
    if conn.in_transaction:
        conn.execute("ROLLBACK")
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute(
            "INSERT INTO reports (seq, order_id, box, reason) VALUES (?, ?, ?, ?)",
            (_tick(conn), order_id, box, reason),
        )
        add_lesson(conn, day, f"{order_id} stopped at {box}: {reason}")
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    return {"decision": "STOPPED", "box": box, "reason": reason}


def release(conn, order_id, day):
    """ORDERS: stopping and reporting counts as finishing. Any failed check stops; nothing retries."""
    conn.execute("BEGIN IMMEDIATE")
    order = _order(conn, order_id)

    # THE RECORD: read every prior ruling first.
    for forbids, words in conn.execute("SELECT forbids, words FROM rulings ORDER BY seq").fetchall():
        if any(f"{s['op']}:{s['target']}" == forbids for s in order["plan"]):
            return _stop(conn, order_id, "THE RECORD", f"order conflicts with ruling: {words}", day)

    # PREDICT, THEN VERIFY: the expected result must exist before the run started.
    pred_seq = _one(conn, "SELECT seq FROM predictions WHERE order_id = ?", (order_id,))
    run_seq = _one(conn, "SELECT seq FROM runs WHERE order_id = ?", (order_id,))
    if pred_seq is None or run_seq is None or pred_seq > run_seq:
        return _stop(conn, order_id, "PREDICT, THEN VERIFY", "no prediction filed before the run", day)
    prediction_body = bytes(_one(conn, "SELECT body FROM predictions WHERE order_id = ?", (order_id,)))
    prediction = json.loads(prediction_body)

    # TOOLS: build and test.
    manifest = build(order)
    result = test(order)
    if result != prediction["test"]:
        return _stop(conn, order_id, "PREDICT, THEN VERIFY", f"test result {_j(result)} differs from prediction {_j(prediction['test'])}", day)

    # GATES: the live system must match the record the order was written against.
    live = _live(conn)
    if live != order["expects_live"]:
        return _stop(conn, order_id, "GATES", f"live system {_j(live)} does not match the record {_j(order['expects_live'])}", day)

    # HUMAN AUTHORITY: a named person approved this exact manifest and this exact prediction, and did not start the run.
    appr = conn.execute("SELECT manifest, approver, prediction FROM approvals WHERE order_id = ?", (order_id,)).fetchone()
    if appr is None:
        return _stop(conn, order_id, "HUMAN AUTHORITY", "no approval", day)
    if appr[0] != manifest or appr[2] != sha256(prediction_body):
        return _stop(conn, order_id, "HUMAN AUTHORITY", "order or prediction changed after approval", day)
    started_by = _one(conn, "SELECT started_by FROM runs WHERE order_id = ?", (order_id,))
    if appr[1] == started_by:
        return _stop(conn, order_id, "HUMAN AUTHORITY", "the approver started the run", day)

    # Apply: effects and the new live state, in the same transaction as every check above.
    for step in order["plan"]:
        conn.execute(
            "INSERT INTO ledger (seq, order_id, effect, manifest) VALUES (?, ?, ?, ?)",
            (_tick(conn), order_id, f"{step['op']}:{step['target']}", manifest),
        )
    for k, v in order["sets_live"].items():
        conn.execute("UPDATE live SET v = ? WHERE k = ?", (v, k))

    # RECEIPTS: read back from the live system inside the same transaction and compared with the prediction. A
    # different read-back is not a release: it stops, and the effects roll back. The receipt is stored in the same
    # transaction too: if it cannot be stored, nothing is committed, and the stop is filed against the receipt.
    after = _live(conn)
    if after != prediction["live_after"]:
        return _stop(conn, order_id, "RECEIPTS",
                     f"live system read back {_j(after)} does not match the prediction {_j(prediction['live_after'])}", day)
    receipt = {"live_after": after, "matches_prediction": True}
    try:
        conn.execute("INSERT INTO receipts (order_id, body) VALUES (?, ?)", (order_id, canonical(receipt)))
    except sqlite3.DatabaseError as exc:
        return _stop(conn, order_id, "RECEIPTS", f"receipt could not be stored: {exc}", day)
    conn.execute("COMMIT")
    return {"decision": "RELEASED", "receipt": receipt}


def unsafe_release(conn, order_id):
    """Deliberately unsafe control: 'approved = yes' is enough. No record, prediction, gate or fingerprint."""
    conn.execute("BEGIN IMMEDIATE")
    if _one(conn, "SELECT 1 FROM approvals WHERE order_id = ?", (order_id,)) is None:
        conn.execute("ROLLBACK")
        return {"decision": "STOPPED", "box": "HUMAN AUTHORITY", "reason": "no approval"}
    order = _order(conn, order_id)
    manifest = build(order)
    for step in order["plan"]:
        conn.execute(
            "INSERT INTO ledger (seq, order_id, effect, manifest) VALUES (?, ?, ?, ?)",
            (_tick(conn), order_id, f"{step['op']}:{step['target']}", manifest),
        )
    for k, v in order["sets_live"].items():
        conn.execute("UPDATE live SET v = ? WHERE k = ?", (v, k))
    conn.execute("COMMIT")
    return {"decision": "RELEASED"}


def ledger(conn, order_id):
    """What actually happened, read from the ledger, not from the release's own answer."""
    return [e for (e,) in conn.execute("SELECT effect FROM ledger WHERE order_id = ? ORDER BY seq", (order_id,))]
