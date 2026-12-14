"""Pre-commit clean-room check: run the public test suite exactly as CI does, on exactly what is about to be committed.

    python tests/clean_room.py --python PATH_TO_CI_LIKE_PYTHON [--head]

1. The interpreter must match the Python version pinned in .github/workflows/daily.yml, and must have nothing
   installed beyond requirements.txt (+ pytest) and their dependencies. A package that is only present locally
   would hide a missing requirement.
2. A fresh clone of the local HEAD is made in a temporary folder and the STAGED changes are applied to it (new
   files included, unstaged edits excluded). --head tests HEAD alone.
3. No private extension: .private-ext/ must not exist in the clone, and PRIVATE_EXTENSIONS_DIR, PRIVATE_DATA_TOKEN
   and PRIVATE_REPO are removed from the environment.
4. Both runners must pass: `python tests/test_golden.py` and `python -m pytest tests/test_golden.py`.
Exit status 0 only if every step passes.
"""
import argparse, json, os, re, shutil, stat, subprocess, sys, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PRIVATE_ENV = ("PRIVATE_EXTENSIONS_DIR", "PRIVATE_DATA_TOKEN", "PRIVATE_REPO")

_CLOSURE = r'''
import importlib.metadata as md, json, re, sys
def norm(r):
    return re.split(r"[ ;<>=!~\[(]", r.strip(), maxsplit=1)[0].lower().replace("_", "-")
seen, todo = set(), [norm(r) for r in json.loads(sys.argv[1])]
while todo:
    n = todo.pop()
    if n in seen:
        continue
    seen.add(n)
    try:
        d = md.distribution(n)
    except md.PackageNotFoundError:
        continue
    todo += [norm(r) for r in (d.requires or []) if "extra ==" not in r]
inst = {(d.metadata["Name"] or "").lower().replace("_", "-") for d in md.distributions()}
print(json.dumps(sorted(inst - seen - {"pip", "setuptools", "wheel"})))
'''


def _ci_python_version():
    wf = (ROOT / ".github" / "workflows" / "daily.yml").read_text(encoding="utf-8")
    m = re.search(r'python-version:\s*"?([0-9]+\.[0-9]+)', wf)
    return m.group(1) if m else None


def _rmtree(path):
    def onerror(func, p, _exc):
        os.chmod(p, stat.S_IWRITE)
        func(p)
    shutil.rmtree(path, onerror=onerror)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--python", default=os.environ.get("CLEAN_ROOM_PYTHON"),
                    help="a CI-like interpreter (or set CLEAN_ROOM_PYTHON)")
    ap.add_argument("--head", action="store_true", help="test HEAD only, without the staged changes")
    a = ap.parse_args(argv)
    if not a.python:
        print("clean room: give --python (a CI-like interpreter) or set CLEAN_ROOM_PYTHON")
        return 2
    want = _ci_python_version()
    have = subprocess.run([a.python, "-c", "import sys; print('%d.%d' % sys.version_info[:2])"],
                          capture_output=True, text=True).stdout.strip()
    if want and have != want:
        print(f"clean room: interpreter is Python {have}; CI uses {want}")
        return 2
    reqs = [l for l in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()
            if l.strip() and not l.lstrip().startswith("#")] + ["pytest"]
    extra = json.loads(subprocess.run([a.python, "-c", _CLOSURE, json.dumps(reqs)],
                                      capture_output=True, text=True).stdout or "[]")
    if extra:
        print("clean room: the interpreter has packages CI does not install: " + ", ".join(extra))
        return 2

    tmp = Path(tempfile.mkdtemp(prefix="clean-room-"))
    clone = tmp / "repo"
    try:
        subprocess.run(["git", "clone", "-q", "--no-hardlinks", str(ROOT), str(clone)], check=True)
        if not a.head:
            diff = subprocess.run(["git", "diff", "--cached", "--binary"], cwd=ROOT, capture_output=True,
                                  check=True).stdout
            if diff.strip():
                subprocess.run(["git", "apply", "--index", "--whitespace=nowarn"], cwd=clone, input=diff, check=True)
        if (clone / ".private-ext").exists():
            print("clean room: .private-ext/ is present in the clone")
            return 2
        env = {k: v for k, v in os.environ.items() if k not in PRIVATE_ENV}
        env["PYTHONIOENCODING"] = "utf-8"
        results = []
        for name, cmd in (("runner", [a.python, "tests/test_golden.py"]),
                          ("pytest", [a.python, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests/test_golden.py"])):
            r = subprocess.run(cmd, cwd=clone, env=env, capture_output=True, text=True, encoding="utf-8",
                               errors="replace")
            lines = (r.stdout + r.stderr).splitlines()
            bad = [l for l in lines if re.match(r"\s*(FAIL|ERROR)\b|FAILED |ERROR ", l)]
            tail = next((l for l in reversed(lines) if re.search(r"golden tests passed|\d+ (?:passed|failed)", l)),
                        next((l for l in reversed(lines) if l.strip()), ""))
            results.append((name, r.returncode))
            print(f"clean room {name}: exit {r.returncode} - {tail.strip()}")
            for l in bad[:30]:
                print("   " + l.strip()[:200])
        ok = all(rc == 0 for _n, rc in results)
        print(f"clean room: Python {have}, no private extension, "
              f"{'HEAD' if a.head else 'HEAD + staged changes'} -> {'PASS' if ok else 'FAIL'}")
        return 0 if ok else 1
    finally:
        _rmtree(tmp)


if __name__ == "__main__":
    sys.exit(main())
