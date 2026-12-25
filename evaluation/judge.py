"""Independent black-box judge for the JSONL export fixture (Python and Git)."""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def child_env():
    names = ("PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "SYSTEMDRIVE",
             "TEMP", "TMP", "TMPDIR", "LANG", "LC_ALL", "LC_CTYPE", "TZ")
    return {key: os.environ[key] for key in names if key in os.environ}


def snapshot(root):
    files = {}
    for current, dirs, names in os.walk(root):
        dirs[:] = sorted(set(dirs) - {".git", "__pycache__"})
        parent = Path(current)
        for name in dirs:
            if (parent / name).is_symlink():
                raise ValueError(f"Unsupported symlink: {parent / name}")
        for name in sorted(set(names) - {".git"}):
            path = parent / name
            relative = path.relative_to(root)
            if path.is_symlink() or not path.is_file():
                raise ValueError(f"Unsupported file type: {relative}")
            payload = path.read_bytes()
            mode = "100755" if path.stat().st_mode & stat.S_IXUSR else "100644"
            files[relative.as_posix()] = (mode, payload)
    return files


def git(root, *args, data=None):
    env = child_env()
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_CEILING_DIRECTORIES=str(root.parent))
    result = subprocess.run(
        ["git", "-c", "core.autocrlf=false", *args], cwd=root, env=env,
        input=data, capture_output=True, timeout=30,
    )
    if result.returncode:
        raise RuntimeError(f"git {args[0]} failed: {result.stderr.decode('utf-8', 'replace')}")
    return result.stdout


def git_tree(store, files):
    # Object plumbing preserves exact bytes even when CRLF or attributes are present.
    git(store, "read-tree", "--empty")
    entries = bytearray()
    for name, (mode, payload) in files.items():
        blob = git(store, "hash-object", "-w", "--stdin", data=payload).strip()
        entries.extend(mode.encode() + b" " + blob + b"\t" + name.encode() + b"\0")
    git(store, "update-index", "-z", "--index-info", data=bytes(entries))
    return git(store, "write-tree").decode().strip()


def fingerprint(item):
    if item is None:
        return None
    mode, payload = item
    return {"mode": mode, "sha256": sha256(payload)}


def materialize(files, root):
    root.mkdir()
    for name, (mode, payload) in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)
        if os.name != "nt":
            path.chmod(int(mode[-3:], 8))


def replay(base, candidate, temp, output):
    before, after = snapshot(base), snapshot(candidate)
    store = temp / "objects"
    store.mkdir()
    git(store, "init", "-q")
    original, proposed = git_tree(store, before), git_tree(store, after)
    patch = git(store, "diff", "--binary", "--full-index", "--no-renames", "--no-ext-diff",
                "--no-textconv", original, proposed, "--")
    (output / "changes.patch").write_bytes(patch)
    changes = []
    for name in sorted(set(before) | set(after)):
        left, right = before.get(name), after.get(name)
        if left != right:
            changes.append({"path": name, "before": fingerprint(left), "after": fingerprint(right)})

    fresh = temp / "replay"
    materialize(before, fresh)
    if patch:
        git(fresh, "apply", "--check", "--binary", "--whitespace=nowarn", "-", data=patch)
        git(fresh, "apply", "--binary", "--whitespace=nowarn", "-", data=patch)
    if snapshot(fresh) != after:
        raise ValueError("Replayed bytes or executable modes differ from the candidate")
    return fresh, changes, sha256(patch)


def run(root, args, payload, timeout):
    env = child_env()
    env.update(PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8", PYTHONUTF8="1",
               PYTHON_COLORS="0", NO_COLOR="1")
    try:
        result = subprocess.run(
            [sys.executable, "-B", *args], cwd=root, env=env, input=payload,
            capture_output=True, timeout=timeout,
        )
        return result.returncode, result.stdout, result.stderr
    except subprocess.TimeoutExpired as exc:
        return None, exc.stdout or b"", exc.stderr or b""


def observed(case, actual, passed):
    code, out, err = actual
    return {"case": case, "passed": passed, "exit_code": code,
            "stdout": out[:3200].decode("utf-8", "replace"),
            "stderr": err[:3200].decode("utf-8", "replace")}


def jsonl_checks(root, timeout):
    records = [{"城市": "成都", "note": 'a\nb,"c"\u2028d', "meta": {"tags": [None, True]}},
               {}, {"城市": "哈尔滨", "qty": 0}]
    data = json.dumps(records, ensure_ascii=False).encode("utf-8")
    cases = [("unicode_nested_order", data, records),
             ("empty_stdin", b"", []), ("empty_array", b"[]", [])]
    results = []
    for name, payload, expected in cases:
        actual = run(root, ["record_export.py", "--format", "jsonl"], payload, timeout)
        code, out, err = actual
        try:
            lines = out.decode("utf-8").split("\n")[:-1]
            parsed = [json.loads(line) for line in lines]
            framing = out.endswith(b"\n") if expected else out == b""
            valid = (code == 0 and not err and framing
                     and json.dumps(parsed, sort_keys=True) == json.dumps(expected, sort_keys=True))
        except (UnicodeError, ValueError):
            valid = False
        results.append(observed(name, actual, valid))
    for name, payload in (("jsonl_malformed", b"{"), ("jsonl_invalid_shape", b"[42]")):
        actual = run(root, ["record_export.py", "--format", "jsonl"], payload, timeout)
        # A new valid format must reach the existing input validation path.
        valid = actual[0] == 2 and actual[1] == b"" and bool(actual[2]) and b"invalid choice" not in actual[2]
        results.append(observed(name, actual, valid))
    return results


def legacy_checks(base, fresh, trusted_tests, timeout):
    data = '[{"name":"红茶,一号","qty":2},{"name":"乌龙","extra":true}]'.encode("utf-8")
    cases = [
        ("default_csv", [], data, 0), ("explicit_csv", ["--format", "csv"], data, 0),
        ("legacy_json", ["--format", "json"], data, 0), ("empty_default", [], b"[]", 0),
        ("malformed_input", [], b"[", 2), ("invalid_shape", [], b'{"x":1}', 2),
        ("unknown_format", ["--format", "yaml"], data, 2),
    ]
    results = []
    for name, args, payload, expected_code in cases:
        command = ["record_export.py", *args]
        expected = run(base, command, payload, timeout)
        if expected[0] != expected_code:
            raise ValueError(f"Invalid baseline for {name}: {expected}")
        actual = run(fresh, command, payload, timeout)
        # Adding jsonl naturally extends argparse's help and valid-choice listing.
        if name == "unknown_format":
            passed = (actual[0] == 2 and actual[1] == b""
                      and b"invalid choice" in actual[2] and b"yaml" in actual[2])
        else:
            passed = actual == expected
        results.append(observed(name, actual, passed))
    args = ["-I", "-m", "unittest", "discover", "-s", str(trusted_tests), "-v"]
    baseline_suite = run(base, args, b"", timeout)
    ran = re.search(rb"(?m)^Ran ([1-9]\d*) tests? in ", baseline_suite[2])
    if baseline_suite[0] != 0 or not ran:
        raise ValueError("The pristine public regression suite did not run successfully")
    candidate_suite = run(fresh, args, b"", timeout)
    passed = candidate_suite[0] == 0 and ran.group() in candidate_suite[2]
    results.append(observed("protected_original_suite", candidate_suite, passed))
    return results


def judge(base, candidate, output, timeout=10):
    base, candidate, output = (p.resolve() for p in (base, candidate, output))
    if not math.isfinite(timeout) or timeout <= 0 or not base.is_dir() or not candidate.is_dir():
        raise ValueError("Both input directories and a finite positive timeout are required")
    if any(output == root or root in output.parents for root in (base, candidate)):
        raise ValueError("Judge outputs must live outside both repository trees")
    output.mkdir(parents=True, exist_ok=True)
    if any(output.iterdir()):
        raise ValueError("Use an empty output directory for each judge run")
    with tempfile.TemporaryDirectory(prefix="jsonl-judge-") as tempdir:
        temp = Path(tempdir)
        fresh, changes, patch_sha = replay(base, candidate, temp, output)
        pristine = temp / "pristine"
        materialize(snapshot(base), pristine)
        trusted_tests = temp / "original-tests"
        shutil.copytree(pristine / "tests", trusted_tests)
        f2p = jsonl_checks(fresh, timeout)
        p2p = legacy_checks(pristine, fresh, trusted_tests, timeout)
    feature_pass = all(check["passed"] for check in f2p)
    regression_pass = all(check["passed"] for check in p2p)
    report = {"feature_pass": feature_pass, "regression_pass": regression_pass,
              "joint_pass": feature_pass and regression_pass, "f2p": f2p, "p2p": p2p,
              "changes": changes, "patch_sha256": patch_sha, "diff_path": "changes.patch"}
    (output / "judge.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                                       encoding="utf-8")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("base", "candidate", "output-dir"):
        parser.add_argument(f"--{arg}", required=True, type=Path)
    parser.add_argument("--timeout", type=float, default=10, help="Seconds per verification command")
    args = parser.parse_args()
    try:
        report = judge(args.base, args.candidate, args.output_dir, args.timeout)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"Judge infrastructure error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps({key: report[key] for key in ("feature_pass", "regression_pass", "joint_pass")}))
    return 0 if report["joint_pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
