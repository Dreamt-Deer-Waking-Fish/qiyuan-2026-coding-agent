"""Bounded repository tools for use inside a disposable execution environment."""

import hashlib
import os
import re
import signal
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path, PureWindowsPath


class ToolError(ValueError):
    """A tool request could not be applied."""


MAX_FILE_BYTES = 1024 * 1024
IGNORED_DIRS = {".git", ".hg", ".svn", ".venv", "venv", "__pycache__", "node_modules",
                ".pytest_cache", ".mypy_cache", ".tox", ".ssh", ".aws", ".gnupg"}


def required_text(action, key, allow_empty=False):
    value = action.get(key)
    if not isinstance(value, str) or (not allow_empty and not value.strip()):
        raise ToolError("Expected a string for " + key)
    return value


def restricted_name(name):
    lower = name.casefold()
    return (lower in IGNORED_DIRS or lower == ".env" or
            (lower.startswith(".env.") and lower != ".env.example") or
            lower.endswith((".pem", ".p12", ".pfx", ".key")) or
            lower in {"id_rsa", "id_ed25519", ".netrc", "_netrc"})


def linklike(path):
    if path.is_symlink():
        return True
    try:
        return bool(getattr(path.lstat(), "st_file_attributes", 0) & 0x400)
    except FileNotFoundError:
        return False


def read_limited(path):
    if not path.is_file() or path.stat().st_size > MAX_FILE_BYTES:
        raise ToolError("Expected a regular file no larger than 1 MiB")
    data = path.read_bytes()
    if len(data) > MAX_FILE_BYTES:
        raise ToolError("File exceeds size limit")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ToolError("File is not UTF-8 text") from exc


def safe_write(path, text):
    data = text.encode("utf-8")
    if len(data) > MAX_FILE_BYTES:
        raise ToolError("Edited content exceeds size limit")
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else 0o644
    with tempfile.NamedTemporaryFile(dir=str(path.parent), delete=False) as temp:
        temp_path = Path(temp.name)
        try:
            temp.write(data)
            temp.flush()
        except BaseException:
            temp.close()
            temp_path.unlink()
            raise
    try:
        os.chmod(str(temp_path), mode)
        os.replace(str(temp_path), str(path))
    finally:
        if temp_path.exists():
            temp_path.unlink()


def fingerprint(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def tail(path, maximum=6500):
    with path.open("rb") as stream:
        stream.seek(0, os.SEEK_END)
        size = stream.tell()
        stream.seek(max(0, size - maximum))
        return stream.read(maximum).decode("utf-8", errors="replace"), size > maximum


class Workspace:
    def __init__(self, root, artifacts):
        self.root = Path(root).resolve(strict=True)
        self.artifacts = Path(artifacts)
        self.originals = {}
        self.original_modes = {}
        self.expected = {}
        self.observed = {}
        self.revision = 0
        self.test_number = 0
        self.deadline = None

    def resolve(self, name, allow_root=False):
        if not isinstance(name, str) or not name or "\x00" in name:
            raise ToolError("Expected a relative repository path")
        portable = name.replace("\\", "/")
        parts = Path(portable).parts
        if (Path(portable).is_absolute() or PureWindowsPath(portable).drive or
                any(p == ".." or restricted_name(p) or ":" in p for p in parts)):
            raise ToolError("Path is outside the permitted repository files")
        current = self.root
        for part in parts:
            current = current / part
            if linklike(current):
                raise ToolError("Symbolic links and junctions are not accessible")
        if current == self.root and not allow_root:
            raise ToolError("Expected a repository file")
        return current

    def files(self, scope):
        if not scope.exists():
            raise ToolError("Path does not exist")
        if scope.is_file():
            yield scope
            return
        for base, dirs, names in os.walk(str(scope), followlinks=False):
            if self.deadline is not None and time.monotonic() >= self.deadline:
                raise ToolError("Repository inspection exceeded the wall-clock budget")
            parent = Path(base)
            dirs[:] = sorted(n for n in dirs if not restricted_name(n) and not linklike(parent / n))
            for name in sorted(names):
                path = parent / name
                if not restricted_name(name) and not linklike(path) and path.is_file():
                    yield path

    def inspect(self, action):
        tool = action["tool"]
        if tool == "read":
            path = self.resolve(required_text(action, "path"))
            content = read_limited(path)
            self.observed[path] = fingerprint(content)
            start, end = action.get("start_line", 1), action.get("end_line")
            if type(start) is not int or start < 1:
                raise ToolError("start_line must be a positive integer")
            if end is None:
                end = start + 119
            if type(end) is not int or end < start:
                raise ToolError("end_line must be no earlier than start_line")
            lines = content.splitlines()
            portion = lines[start - 1:min(end, start + 119)]
            excerpt = "\n".join(portion)
            return {"path": path.relative_to(self.root).as_posix(), "start_line": start,
                    "end_line": start + len(portion) - 1, "total_lines": len(lines),
                    "text": excerpt[:14000], "truncated": end > start + 119 or len(excerpt) > 14000,
                    "sha256": self.observed[path]}
        scope = self.resolve(action.get("path", "."), allow_root=True)
        query = required_text(action, "query") if tool == "search" else None
        result = []
        for count, path in enumerate(self.files(scope)):
            if self.deadline is not None and time.monotonic() >= self.deadline:
                raise ToolError("Repository inspection exceeded the wall-clock budget")
            if count >= 4000 or len(result) >= 60:
                return {"items": result[:60], "truncated": True}
            rel = path.relative_to(self.root).as_posix()
            if tool == "list":
                result.append(rel)
                continue
            try:
                content = read_limited(path)
            except (ToolError, OSError):
                continue
            for i, line in enumerate(content.splitlines(), 1):
                if query in line:
                    result.append({"path": rel, "line": i, "text": line[:240]})
                    if len(result) == 60:
                        return {"items": result, "truncated": True}
        return {"items": result, "truncated": False}

    def edit(self, action):
        path = self.resolve(required_text(action, "path"))
        operation = action.get("operation", "replace")
        original = read_limited(path) if path.exists() else None
        if path in self.expected and self.expected[path] != original:
            raise ToolError("The file changed outside this edit session")
        if original is not None and path in self.observed and self.observed[path] != fingerprint(original):
            raise ToolError("Stale read; read the current file and retry")
        if operation == "create":
            if original is not None:
                raise ToolError("Create requires an absent path")
            updated = required_text(action, "content", allow_empty=True)
        elif operation in {"replace", "delete"}:
            if original is None:
                raise ToolError("Edit target does not exist")
            old = required_text(action, "old", allow_empty=operation == "delete")
            newline = "\r\n" if "\r\n" in original and "\n" not in original.replace("\r\n", "") else "\n"
            old = old.replace("\r\n", "\n").replace("\n", newline)
            if operation == "delete":
                if old != original:
                    raise ToolError("Delete requires the exact full file content")
                updated = None
            else:
                if original.count(old) != 1:
                    raise ToolError("Replacement anchor must match exactly once; reread a wider fragment")
                new = required_text(action, "new", allow_empty=True)
                updated = original.replace(old, new.replace("\r\n", "\n").replace("\n", newline), 1)
        else:
            raise ToolError("Unknown edit operation")
        if original == updated:
            raise ToolError("Edit would make no change")
        if original is not None and path not in self.original_modes:
            self.original_modes[path] = stat.S_IMODE(path.stat().st_mode)
        if updated is None:
            path.unlink()
        else:
            safe_write(path, updated)
        self.originals.setdefault(path, original)
        self.expected[path] = updated
        if updated is not None:
            self.observed[path] = fingerprint(updated)
        else:
            self.observed.pop(path, None)
        self.revision += 1
        return {"path": path.relative_to(self.root).as_posix(), "operation": operation,
                "revision": self.revision}

    def changes(self):
        return sorted(p.relative_to(self.root).as_posix() for p, text in self.expected.items()
                      if self.originals[p] != text)

    def restore(self, snapshot):
        # Only restore files this session edited; never overwrite unrelated changes.
        for path, expected in self.expected.items():
            self.resolve(path.relative_to(self.root).as_posix())
            actual = read_limited(path) if path.exists() else None
            if actual != expected:
                raise ToolError("Cannot restore snapshot over externally changed file")
        for path, current in list(self.expected.items()):
            target = snapshot.get(path, self.originals[path])
            if current == target:
                continue
            if target is None:
                path.unlink()
            else:
                safe_write(path, target)
                if path in self.original_modes:
                    os.chmod(str(path), self.original_modes[path])
            self.expected[path] = target

    def command(self, action):
        args = action.get("command")
        if (not isinstance(args, list) or not 2 <= len(args) <= 48 or
                any(not isinstance(arg, str) or not arg or len(arg) > 800 for arg in args)):
            raise ToolError("test.command must be a nonempty Python argument list")
        if args[0] not in ("python", "python3"):
            raise ToolError("Supported executable: python")
        if args[1] == "-m":
            if len(args) < 3:
                raise ToolError("Missing Python module")
            module = args[2]
            if module != "unittest":
                if not re.fullmatch(r"[A-Za-z_]\w*(\.[A-Za-z_]\w*)*", module):
                    raise ToolError("Invalid local module")
                source = module.replace(".", "/")
                if not (self.resolve(source + ".py").is_file() or
                        self.resolve(source + "/__main__.py").is_file()):
                    raise ToolError("Only unittest and repository-local modules are supported")
            flags = args[3:]
        else:
            source = self.resolve(args[1])
            if source.suffix.lower() != ".py" or not source.is_file():
                raise ToolError("Expected a repository-local Python entry point")
            flags = args[2:]
        for item in flags:
            value = item.split("=", 1)[-1] if "=" in item else item
            if args[1:3] == ["-m", "unittest"] and len(item) > 2 and item[:2] in {"-s", "-t"}:
                value = item[2:]
            if "/" in value or "\\" in value or PureWindowsPath(value).drive or value == "..":
                self.resolve(value, allow_root=True)
        return [sys.executable, "-B"] + args[1:]

    def test(self, action, timeout):
        argv = self.command(action)
        self.test_number += 1
        base = self.artifacts / ("test-%03d" % self.test_number)
        stdout_path, stderr_path = base.with_suffix(".stdout"), base.with_suffix(".stderr")
        keep = {"PATH", "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "TEMP", "TMP", "TMPDIR",
                "LANG", "LC_ALL", "LC_CTYPE", "TZ", "PATHEXT", "COMSPEC"}
        env = {k: v for k, v in os.environ.items() if k.upper() in keep}
        env.update(PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
        timed_out = False
        with stdout_path.open("wb") as stdout, stderr_path.open("wb") as stderr:
            process = subprocess.Popen(argv, cwd=str(self.root), env=env, stdin=subprocess.DEVNULL,
                                       stdout=stdout, stderr=stderr, start_new_session=(os.name == "posix"))
            try:
                process.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                timed_out = True
                if os.name == "posix":
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                else:
                    process.kill()
                process.wait()
        out, clipped_out = tail(stdout_path)
        err, clipped_err = tail(stderr_path)
        count, skipped = None, 0
        if action["command"][1:3] == ["-m", "unittest"]:
            matches = re.findall(r"^Ran (\d+) tests?\b", err, re.MULTILINE)
            count = int(matches[-1]) if matches else 0
            skips = re.findall(r"^(?:OK|FAILED) \([^\n)]*\bskipped=(\d+)", err, re.MULTILINE)
            skipped = int(skips[-1]) if skips else 0
        help_only = any(flag in {"--help", "-h", "--version"} for flag in action["command"][2:])
        exercised = count is None or count > skipped
        return {"passed": process.returncode == 0 and not timed_out and exercised and not help_only,
                "exit_code": process.returncode, "timeout": timed_out, "test_count": count,
                "skipped_count": skipped,
                "coverage": "unittest" if count is not None else "entrypoint_smoke",
                "stdout": out, "stderr": err, "truncated": clipped_out or clipped_err,
                "stdout_file": stdout_path.name, "stderr_file": stderr_path.name}
