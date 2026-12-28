"""
Stops a deploy when a migration made automatically would remove data.

Run after `makemigrations` in CI. Looks at migration files that git does not know yet (the ones
just generated) and fails on operations that drop or rename tables or columns. Those must be
written and reviewed by a person, then committed, never generated on the way to production.
Also refuses two migrations with the same number (a file uploaded twice or a missing upload).
"""
import collections
import pathlib
import re
import subprocess
import sys

DANGEROUS = ("RemoveField", "DeleteModel", "RenameField", "RenameModel", "RemoveConstraint",
             "RemoveIndex", "AlterUniqueTogether")

root = pathlib.Path(__file__).resolve().parents[1]
mig_dir = root / "api" / "migrations"
status = subprocess.run(["git", "status", "--porcelain", "--", str(mig_dir)], capture_output=True, text=True,
                        cwd=root).stdout
new = [root / line[3:].strip() for line in status.splitlines() if line.startswith("??")]

bad = []
for path in new:
    text = path.read_text()
    for op in DANGEROUS:
        if re.search(rf"migrations\.{op}\(", text):
            bad.append(f"{path.name}: {op}")

numbers = collections.Counter(p.name[:4] for p in mig_dir.glob("[0-9][0-9][0-9][0-9]_*.py"))
dupes = [n for n, c in numbers.items() if c > 1]

if bad:
    print("::error::A generated migration would remove or rename data:", *bad, sep="\n  ")
    print("Write this migration by hand (keep the data), commit it, then deploy again.")
if dupes:
    print("::error::Two migration files share a number:", ", ".join(dupes))
    print("Delete the wrong one (or upload the missing one), then deploy again.")
sys.exit(1 if bad or dupes else 0)
