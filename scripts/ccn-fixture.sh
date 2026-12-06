#!/bin/sh
# Build a fixture repo for experiments/complexity-shipping.yaml from a dir with common/ and
# one dir per variant (flat/, tangled/, ...).
# Usage: ccn-fixture.sh <fixture-dir> [dest]   (default dest: <fixture-dir>-repo, replaced)
# One orphan branch per variant, one commit each with the same message and fixed dates, so
# an unchanged source gives the same SHAs and so the same run IDs.
set -eu

src="$(cd "${1:?usage: ccn-fixture.sh <fixture-dir> [dest]}" && pwd)"
dest="${2:-$src-repo}"

exec python3 - "$src" "$dest" <<'PY'
import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

STAMP_VERSION = b"ccn-fixture-v1\0"
WHO = b"fixture <fixture@example.com> 1767225600 +0000"
MSG = b"Add shipping quote calculator\n"


def walk_files(root: Path) -> dict[str, tuple[str, bytes]]:
    out: dict[str, tuple[str, bytes]] = {}
    for dirpath, dirnames, filenames in os.walk(root, followlinks=True):
        dirnames[:] = sorted(d for d in dirnames if d != "__pycache__")
        for fn in sorted(filenames):
            fp = Path(dirpath) / fn
            rel = fp.relative_to(root).as_posix()
            mode = "100755" if (fp.stat().st_mode & 0o111) else "100644"
            out[rel] = (mode, fp.read_bytes())
    return out


def quote_path(rel: str) -> bytes:
    if any(c in rel for c in ('"', "\n", "\\")) or rel.startswith('"'):
        escaped = rel.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
        return f'"{escaped}"'.encode()
    return rel.encode()


def up_to_date(dest: Path, first: str, digest: str) -> bool:
    stamp = dest / ".git" / "th-fixture-hash"
    if not stamp.is_file() or stamp.read_text().strip() != digest:
        return False
    head = subprocess.run(
        ["git", "symbolic-ref", "--short", "HEAD"], cwd=dest, capture_output=True, text=True
    )
    if head.returncode != 0 or head.stdout.strip() != first:
        return False
    status = subprocess.run(
        ["git", "status", "--porcelain"], cwd=dest, capture_output=True, text=True
    )
    return status.returncode == 0 and status.stdout == ""


def main() -> None:
    src = Path(sys.argv[1])
    dest = Path(sys.argv[2])
    variants = sorted(d.name for d in src.iterdir() if d.is_dir() and d.name != "common")
    if not variants:
        sys.exit(f"no variant directories in {src}")
    first = variants[0]

    common_files = walk_files(src / "common")
    trees: list[tuple[str, dict[str, tuple[str, bytes]]]] = []
    h = hashlib.sha256(STAMP_VERSION)
    for v in variants:
        files = dict(common_files)
        files.update(walk_files(src / v))
        trees.append((v, files))
        h.update(v.encode() + b"\0")
        for rel in sorted(files):
            mode, data = files[rel]
            h.update(rel.encode() + b"\0" + mode.encode() + b"\0")
            h.update(hashlib.sha256(data).digest())
    digest = h.hexdigest()

    if not up_to_date(dest, first, digest):
        shutil.rmtree(dest, ignore_errors=True)
        dest.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", "-b", first, str(dest)], check=True)

        # Deduplicate blobs across branches with fast-import marks so common/ files write once.
        marks: dict[bytes, int] = {}
        chunks: list[bytes] = []
        for _, files in trees:
            for _, data in files.values():
                if data not in marks:
                    mark = len(marks) + 1
                    marks[data] = mark
                    chunks.append(f"blob\nmark :{mark}\ndata {len(data)}\n".encode())
                    chunks.append(data)
                    chunks.append(b"\n")
        for v, files in trees:
            chunks.append(f"commit refs/heads/{v}\n".encode())
            chunks.append(b"author " + WHO + b"\n")
            chunks.append(b"committer " + WHO + b"\n")
            chunks.append(f"data {len(MSG)}\n".encode() + MSG)
            chunks.append(b"deleteall\n")
            for rel in sorted(files):
                mode, data = files[rel]
                chunks.append(
                    f"M {mode} :{marks[data]} ".encode() + quote_path(rel) + b"\n"
                )
        chunks.append(b"done\n")
        subprocess.run(
            ["git", "fast-import", "--quiet", "--done"],
            cwd=dest,
            input=b"".join(chunks),
            check=True,
        )
        subprocess.run(["git", "checkout", "-q", first], cwd=dest, check=True)
        (dest / ".git" / "th-fixture-hash").write_text(digest + "\n")

    subprocess.run(
        ["git", "for-each-ref", "--format=%(refname:short) %(objectname:short)", "refs/heads"],
        cwd=dest,
        check=True,
    )


if __name__ == "__main__":
    main()
PY
