# The AI agent harness, turned around: a release you can rerun

**If any check fails, does anything still reach the live system?**

**No.** In every stopped case below, and in case 18 where the stop's own record cannot be written, the ledger records zero effects and the live system is unchanged. The one case that does reach the live system is a deliberately unsafe control, and the ledger shows exactly what it let through.

This is a small, runnable model of how [CustodyIQ](https://custodyiq.net) releases software under authority. It is not CustodyIQ's release pipeline and contains none of its code. It is published so anyone can run it, check it, and use the pattern in their own systems.

The release gates themselves, as GitHub Actions workflows you can adopt: [release-gate-pipeline](https://github.com/CustodyIQ-LLC/release-gate-pipeline).

## The nine boxes, each a check in code

| Box | What it means here | Shown by |
| --- | --- | --- |
| **Builder** | Works one written order at a time. | every case |
| **The record** | Reads every prior ruling first. An order that conflicts with one stops. | case 2 |
| **Lessons** | Every stop adds one dated line, filed together with its report: both or neither. Lessons can't be edited or deleted. | cases 2–7, 9–18 |
| **Orders** | Stopping and reporting counts as finishing. Nothing retries. | cases 2–7, 10–17 |
| **Tools** | The build fixes the fingerprint of the whole order: the plan, the live state it expects and the live state it sets. The tests are deterministic. | every case |
| **Predict, then verify** | The expected result must be written down before the run starts. Any difference stops everything. | cases 3, 4, 13 |
| **Gates** | A release halts if the live system doesn't match the record. | case 5 |
| **Human authority** | A named person approves the exact fingerprint and the prediction on file, and can't be the one who started the run. Any change to either after the approval stops. | cases 6, 7, 10–12, 14 |
| **Receipts** | Read back from the live system inside the release's transaction and compared with the prediction. A different read-back stops. The receipt is stored in the same transaction as the effects: no receipt, no release. The ledger can't be rewritten. | cases 1, 9, 15–17 |

And the line underneath: **same evidence, same answer.** The whole suite runs twice, and both runs must produce identical output.

## What happened

| Case | Decision | Effects in the ledger |
| --- | --- | ---: |
| 1. Every box passes | `RELEASED`, receipt matches the prediction | 2 |
| 2. Order conflicts with a prior ruling | `STOPPED` at the record | 0 |
| 3. Prediction written after the run started | `STOPPED` at predict, then verify | 0 |
| 4. Test result differs from the prediction | `STOPPED` at predict, then verify | 0 |
| 5. Live system changed by hand, no longer matches the record | `STOPPED` at gates | 0 |
| 6. Plan edited after it was approved | `STOPPED` at human authority | 0 |
| 7. The approver also started the run | `STOPPED` at human authority | 0 |
| **8. Unsafe control:** "approved = yes" is enough | `RELEASED` | 2, including `deploy:app_v2_unreviewed`, which nobody approved |
| 9. Try to delete the ledger and the lessons | refused by the database | unchanged |
| 10. Resulting live state edited after it was approved | `STOPPED` at human authority | 0 |
| 11. Live system changed by hand, and the expected live state edited after approval to match | `STOPPED` at human authority | 0 |
| 12. Live system applies something else, and the prediction edited after approval to match it | `STOPPED` at human authority | 0 |
| 13. Predicted test result edited after approval | `STOPPED` at predict, then verify (the earlier check fails first) | 0 |
| 14. A field added to the order after approval | `STOPPED` at human authority | 0 |
| 15. The receipt cannot be stored | `STOPPED` at receipts | 0 |
| 16. The same release started again after case 15 | `STOPPED` at receipts again | 0 |
| 17. Live system applies something else: the read-back differs from the prediction | `STOPPED` at receipts | 0 |
| 18. A stop whose lesson cannot be written | the error is raised; no report and no lesson are left without each other | 0 |

Case 8 uses the same edit as case 6. The safe release stops it. The unsafe one, which only checks that an approval exists, lets the unreviewed deploy through. That's why the approval has to name the exact fingerprint, and why the result is read from the ledger, not from what the release reports about itself.

## How it works

- One SQLite database stands in for everything a release touches: rulings, lessons, the order, the prediction, the approval, the live system, the ledger and the receipts.
- A release is **one transaction**: every check, the effects, the new live state, the read-back and the receipt. It commits only after the receipt is stored. A refusal at any point, including a read-back that differs from the prediction or a receipt that can't be stored, rolls everything back, so a stopped release can't leave half an effect behind, and a release that commits always has its receipt.
- A stop is then recorded in a **second transaction**: the report and the lesson are written together, or neither is. If they can't be written, the error is raised to the caller rather than hidden; the release has still written nothing (case 18).
- The approval binds the fingerprint of the whole order and the prediction that was on file when it was given. Editing any field of the order, or the prediction, after the approval stops the release at human authority, unless an earlier check already stops it (case 13).
- "Before" is a logical clock in the database, not the wall clock, so the output is the same on every machine.
- The ledger and the lessons are append-only, enforced by the database itself.

## Reproduce

With Python 3.11 or later, from a checkout:

    python tools/reproduce.py

It runs `checkpoint.py`, compares the output line for line with `EXPECTED.jsonl` (the recorded run), and prints `PASS` or `FAIL`. No dependencies beyond the standard library.

The GitHub workflow runs the same check on Linux, macOS and Windows with Python 3.11, 3.12 and 3.13. A run in this repository is a repeat. An independent reproduction is someone outside forking it and running it in their own account, then reading the output, not just the green check.

## Scope

Synthetic, local and sequential. One database, so no cross-system commit ordering, network faults or concurrent writers. The builder is a script, not an AI model: the point is the harness around it.

## Credit

The release practice modeled here is CustodyIQ's own. Only the way this public test is presented, a ledger anyone can rerun plus a deliberately unsafe control, follows Ricky Jones's £25 refund test at [AlvianTech](https://github.com/LalaSkye/refund-commit-evidence), which CustodyIQ reran independently.

## Licence

MIT. See `LICENSE`.
