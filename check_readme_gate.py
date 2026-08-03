"""Fail if the README's pasted gate output no longer matches the real report.

The README pastes the harness output verbatim, because the numbers are the
argument and a summary of them is not. A verbatim paste goes stale silently:
it did, twice, and both times a human noticed rather than a check.

Run with a captured output file, which is what CI does so the harness is not
executed a third time:

    python eval_harness.py --graph | tee gate.txt
    python check_readme_gate.py gate.txt

Run with no argument to capture it here, which is the convenient local form:

    python check_readme_gate.py

This deliberately lives OUTSIDE the test suite. eval_harness runs every
test_*.py, so a test that ran the harness would recurse into itself.
"""
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).parent
README = ROOT / "README.md"
FENCE = "```"
FIRST_LINE = "===== V1 (frozen set) ====="


def _significant(lines):
    """Drop blanks and the COMBINED per-metric detail, which the README omits
    because the section header already gives the count."""
    return [line.rstrip() for line in lines
            if line.strip() and not line.strip().startswith("ok ")
            and not line.strip().startswith("FAIL ")]


def pasted_block(readme_text):
    if FIRST_LINE not in readme_text:
        raise SystemExit("README no longer contains a pasted gate block. If "
                         "that was deliberate, delete this check with it.")
    after = readme_text.split(f"{FENCE}\n{FIRST_LINE}", 1)[1]
    body = after.split(FENCE, 1)[0]
    return _significant((FIRST_LINE + body).split("\n"))


def live_block(output):
    if FIRST_LINE not in output:
        raise SystemExit("harness output did not contain the report; the gate "
                         "probably failed before printing it")
    return _significant(output[output.index(FIRST_LINE):].split("\n"))


def capture():
    result = subprocess.run([sys.executable, str(ROOT / "eval_harness.py"),
                             "--graph"], capture_output=True, text=True)
    return result.stdout


def main(argv):
    output = (pathlib.Path(argv[1]).read_text() if len(argv) > 1 else capture())
    pasted = pasted_block(README.read_text())
    live = live_block(output)

    mismatches = []
    for i in range(max(len(pasted), len(live))):
        want = live[i] if i < len(live) else "(line missing from README)"
        got = pasted[i] if i < len(pasted) else "(extra line in README)"
        if want != got:
            mismatches.append((i + 1, got, want))

    if not mismatches:
        print(f"README gate block matches the report ({len(live)} lines).")
        return 0

    print(f"README gate block is STALE: {len(mismatches)} line(s) differ.\n")
    for number, got, want in mismatches:
        print(f"  line {number}")
        print(f"    README: {got}")
        print(f"    actual: {want}")
    print("\nRe-paste the current output into README.md. The numbers are the "
          "argument, so they have to be the current ones.")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
