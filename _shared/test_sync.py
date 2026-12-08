import json
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SYNC = HERE / "sync.py"


def test_check_fails_when_a_vendored_copy_drifts(tmp_path):
    root = tmp_path
    shared = root / "_shared"
    (shared / "scripts").mkdir(parents=True)
    (shared / "scripts" / "_pup.py").write_text("ORIGINAL\n")
    (shared / "manifest.json").write_text(
        json.dumps({"dd-example": ["scripts/_pup.py"]})
    )
    (root / "dd-example" / "scripts").mkdir(parents=True)
    (root / "dd-example" / "scripts" / "_pup.py").write_text("DRIFTED\n")

    result = subprocess.run(
        [sys.executable, str(SYNC), "--check", "--root", str(root)],
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert "dd-example/scripts/_pup.py" in result.stdout + result.stderr


def test_sync_writes_the_copy_and_check_then_passes(tmp_path):
    root = tmp_path
    shared = root / "_shared"
    (shared / "scripts").mkdir(parents=True)
    (shared / "scripts" / "_pup.py").write_text("ORIGINAL\n")
    (shared / "manifest.json").write_text(
        json.dumps({"dd-example": ["scripts/_pup.py"]})
    )
    (root / "dd-example").mkdir()

    assert subprocess.run(
        [sys.executable, str(SYNC), "--root", str(root)]
    ).returncode == 0
    copy = (root / "dd-example" / "scripts" / "_pup.py").read_text()
    assert copy.startswith("# GENERATED FROM _shared/scripts/_pup.py")
    assert copy.endswith("ORIGINAL\n")
    assert subprocess.run(
        [sys.executable, str(SYNC), "--check", "--root", str(root)]
    ).returncode == 0


def test_markdown_and_shell_copies_are_bannered_idempotent_and_executable(tmp_path):
    root = tmp_path
    shared = root / "_shared"
    (shared / "references").mkdir(parents=True)
    (shared / "scripts").mkdir(parents=True)
    (shared / "references" / "preflight.md").write_text("# Preflight\n")
    (shared / "scripts" / "dd-env.sh").write_text("echo hi\n")
    (shared / "manifest.json").write_text(
        json.dumps({"dd-example": ["references/preflight.md", "scripts/dd-env.sh"]})
    )

    assert subprocess.run(
        [sys.executable, str(SYNC), "--root", str(root)]
    ).returncode == 0

    markdown = root / "dd-example" / "references" / "preflight.md"
    shell = root / "dd-example" / "scripts" / "dd-env.sh"
    assert markdown.read_text().startswith("<!-- GENERATED FROM _shared/references/preflight.md")
    assert markdown.read_text().endswith("# Preflight\n")
    assert shell.read_text().startswith("# GENERATED FROM _shared/scripts/dd-env.sh")
    assert os.access(shell, os.X_OK)

    first = markdown.read_text()
    assert subprocess.run(
        [sys.executable, str(SYNC), "--root", str(root)]
    ).returncode == 0
    assert markdown.read_text() == first
    assert subprocess.run(
        [sys.executable, str(SYNC), "--check", "--root", str(root)]
    ).returncode == 0
