import os
import argparse
import sys
import zipfile
import fnmatch
from datetime import datetime
from pathlib import Path

from bump import (
    bump_version as bump_patch_version,
    read_current_version,
    sync_version,
    validate_version,
)

# Configuration
ADDON_NAME = "Anki_Terminator_Companion"
ADDON_DIR = "addon"

def load_gitignore_patterns(root_dir: Path) -> list[str]:
    gitignore_path = root_dir / ".gitignore"
    if not gitignore_path.exists():
        return []
    
    patterns = []
    with gitignore_path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            patterns.append(line)
    return patterns

def _segments_match(path_segs, pat_segs):
    """Segment-wise fnmatch where * does not cross / and ** spans segments."""
    if not pat_segs:
        return not path_segs
    head, rest = pat_segs[0], pat_segs[1:]
    if head == "**":
        return any(_segments_match(path_segs[i:], rest) for i in range(len(path_segs) + 1))
    if not path_segs:
        return False
    return fnmatch.fnmatchcase(path_segs[0], head) and _segments_match(path_segs[1:], rest)


def is_ignored(path: Path, root_dir: Path, patterns: list[str], is_dir: bool = False) -> bool:
    rel_path = path.relative_to(root_dir).as_posix()
    parts = rel_path.split("/")

    if ".git" in parts:
        return True

    ignored = False
    for raw in patterns:
        negated = raw.startswith("!")
        pat = raw[1:] if negated else raw
        dir_only = pat.endswith("/")
        anchored = pat.startswith("/") or ("/" in pat.rstrip("/"))
        pat = pat.strip("/")
        if not pat:
            continue
        pat_segs = pat.split("/")
        matched = False
        if anchored:
            # Anchored path: match the full path or any ancestor directory from root.
            for i in range(1, len(parts) + 1):
                if _segments_match(parts[:i], pat_segs):
                    if dir_only and not is_dir and i == len(parts):
                        continue
                    matched = True
                    break
        else:
            for idx, seg in enumerate(parts):
                is_last = idx == len(parts) - 1
                if dir_only and is_last and not is_dir:
                    continue
                if fnmatch.fnmatchcase(seg, pat):
                    matched = True
                    break
        if matched:
            ignored = not negated
    return ignored


def artifact_names(
    addon_name: str,
    version: str,
    when: datetime | None = None,
) -> tuple[str, str]:
    dt = when or datetime.today()
    timestamp = dt.strftime("%Y%m%d%H%M")
    base = f"{addon_name}_v{version}_{timestamp}"
    return f"{base}.zip", f"{base}.ankiaddon"

def bump_version(addon_path: Path | None = None) -> int:
    target = addon_path or Path(ADDON_DIR)
    return bump_patch_version(target)

def resolve_build_version(
    addon_path: Path,
    explicit_version: str | None = None,
) -> str:
    if explicit_version is None:
        code = bump_version(addon_path)
        if code != 0:
            raise RuntimeError("Failed to bump version.")
        return read_current_version(addon_path)

    version = validate_version(explicit_version)
    sync_version(version, addon_path)
    print(f"Using explicit version: {version}")
    return version

def create_ankiaddon(explicit_version: str | None = None) -> int:
    root_dir = Path(__file__).resolve().parent
    addon_path = root_dir / ADDON_DIR

    if not addon_path.exists():
        print(f"Error: {ADDON_DIR} directory not found.")
        return 1

    try:
        build_version = resolve_build_version(addon_path, explicit_version)
    except Exception as e:
        print(f"Error: Could not prepare build version: {e}")
        return 1

    zip_name, final_name = artifact_names(ADDON_NAME, build_version)
    final_path = root_dir / final_name
    gitignore_patterns = load_gitignore_patterns(root_dir)

    print(f"Creating {final_name} from {ADDON_DIR} using .gitignore rules...")

    # Build to a temp name first; only replace existing artifacts once the
    # new package is known-good, and resolve outputs against the repo root
    # (not the caller's CWD).
    tmp_path = root_dir / f".{zip_name}.tmp"
    try:
        with zipfile.ZipFile(tmp_path, 'w', zipfile.ZIP_DEFLATED) as zipf:
            for root, dirs, files in os.walk(addon_path):
                pruned_dirs = []
                for d in sorted(dirs):
                    dir_path = Path(root) / d
                    if not is_ignored(dir_path, root_dir, gitignore_patterns, is_dir=True):
                        pruned_dirs.append(d)
                dirs[:] = pruned_dirs

                for file in sorted(files):
                    file_path = Path(root) / file
                    if is_ignored(file_path, root_dir, gitignore_patterns):
                        continue
                    # Build-tool skips apply only at the archive root.
                    if file_path.parent == addon_path and file in ['bump.py', 'make_ankiaddon.py', 'DEVELOPMENT.md']:
                        continue
                    if file_path.parent == addon_path and any(file.startswith(n) for n in ['antigravity-proxy-linux', 'antigravity-proxy-windows', 'antigravity-proxy-darwin']):
                        continue
                    archive_name = file_path.relative_to(addon_path)
                    info = zipfile.ZipInfo(archive_name.as_posix(), date_time=(1980, 1, 1, 0, 0, 0))
                    info.compress_type = zipfile.ZIP_DEFLATED
                    info.external_attr = 0o100644 << 16
                    zipf.writestr(info, file_path.read_bytes())
    except Exception as e:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        print(f"Error: packaging failed: {e}")
        return 1

    for old in root_dir.glob("*.ankiaddon"):
        try:
            old.unlink()
        except OSError:
            pass
    os.replace(tmp_path, final_path)
    print(f"Successfully created: {final_path}")
    return 0


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Create .ankiaddon package. "
            "If no version is provided, patch version is auto-bumped via bump.py."
        )
    )
    parser.add_argument(
        "version",
        nargs="?",
        help="Optional explicit version (major.minor[.patch]) to set before packaging.",
    )
    return parser.parse_args(argv[1:])

def main(argv: list[str]) -> int:
    args = parse_args(argv)
    return create_ankiaddon(args.version)

if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
