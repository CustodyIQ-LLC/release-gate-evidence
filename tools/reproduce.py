"""Run checkpoint.py and compare its output, line for line, with EXPECTED.jsonl.

Prints the platform, the output, and PASS or FAIL. Exits non-zero on any difference.
"""

import hashlib
import platform
import sqlite3
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main():
    print(f"OS: {platform.platform()}")
    print(f"Python: {platform.python_version()}")
    print(f"SQLite: {sqlite3.sqlite_version}")

    expected_bytes = (ROOT / "EXPECTED.jsonl").read_bytes()
    expected = expected_bytes.decode("utf-8").splitlines()
    print(f"EXPECTED.jsonl sha256: {hashlib.sha256(expected_bytes).hexdigest()}")

    command = [sys.executable, "-I", "-B", "checkpoint.py"]
    print(f"Command: {' '.join(command[1:])}")
    result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True)
    actual = result.stdout.splitlines()

    print("Output:")
    for line in actual:
        print(line)
    if result.returncode != 0:
        print(result.stderr)
        print(f"FAIL: checkpoint.py exited {result.returncode}")
        return 1

    if actual == expected:
        print("PASS")
        return 0

    for i, (a, e) in enumerate(zip(actual, expected), start=1):
        if a != e:
            print(f"FAIL: line {i} differs")
            print(f"  expected: {e}")
            print(f"  actual:   {a}")
            return 1
    print(f"FAIL: {len(actual)} lines produced, {len(expected)} expected")
    return 1


if __name__ == "__main__":
    sys.exit(main())
