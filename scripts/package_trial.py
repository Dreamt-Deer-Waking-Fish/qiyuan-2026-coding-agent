"""Build deterministic runtime and public-input archives for a single GPU trial."""

import argparse
import gzip
import hashlib
from pathlib import Path
import tarfile
import tempfile


ROOT = Path(__file__).resolve().parents[1]


def build_archive(target, entries):
    with target.open("xb") as raw, gzip.GzipFile(fileobj=raw, filename="", mode="wb", mtime=0) as gz:
        with tarfile.open(fileobj=gz, mode="w") as archive:
            for source, name in sorted(entries, key=lambda item: item[1]):
                if not source.is_file() or source.is_symlink():
                    raise ValueError(f"Expected a regular source file: {source}")
                info = tarfile.TarInfo(name)
                info.size = source.stat().st_size
                info.mode = 0o755 if name.endswith(".sh") else 0o644
                with source.open("rb") as stream:
                    archive.addfile(info, stream)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=ROOT / "output" / "release")
    directory = parser.parse_args().output_dir.resolve()
    directory.mkdir(exist_ok=True, parents=True)
    # Keep evaluator assets, development transcripts and local metadata off the node.
    runtime = [(ROOT / name, name) for name in (
        "install.sh", "start_model.sh", "run_agent.sh", "scripts/gpu_trial.sh",
        "coding_agent/__init__.py", "coding_agent/controller.py", "coding_agent/workspace.py",
        "coding_agent/model.py", "coding_agent/probe.py",
    )]
    base = ROOT / "examples" / "jsonl" / "base"
    inputs = [(ROOT / "examples" / "jsonl" / "task.md", "task.md")]
    for path in base.rglob("*"):
        relative = path.relative_to(base)
        if path.is_file() and not (set(relative.parts) & {".git", "__pycache__"}) and path.suffix != ".pyc":
            inputs.append((path, "repo/" + relative.as_posix()))
    if len(inputs) < 2:
        parser.error("The public example repository is missing")
    with tempfile.TemporaryDirectory() as tmp:
        staging = Path(tmp)
        checksums = []
        for name, entries in (("agent-runtime.tar.gz", runtime), ("jsonl-input.tar.gz", inputs)):
            output = staging / name
            build_archive(output, entries)
            checksums.append(f"{hashlib.sha256(output.read_bytes()).hexdigest()}  {name}")
        (staging / "SHA256SUMS").write_text("\n".join(checksums) + "\n", encoding="ascii")
        files = list(staging.iterdir())
        for path in files:
            target = directory / path.name
            if target.exists() and target.read_bytes() != path.read_bytes():
                parser.error(f"Existing release differs; choose a new directory: {target}")
        for path in files:
            target = directory / path.name
            if not target.exists():
                with target.open("xb") as stream:
                    stream.write(path.read_bytes())
    print("\n".join(checksums))


if __name__ == "__main__":
    main()
