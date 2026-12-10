"""Importing penguinbox has no side effects: it reads no .env and changes no environment variable."""

import subprocess
import sys

PROBE = "PENGUINBOX_IMPORT_PROBE"

# a fresh interpreter, so an earlier import in this test run can't hide a side effect
SCRIPT = (
    "import os\n"
    "before = dict(os.environ)\n"
    "import penguinbox, penguinbox.history\n"
    "print(dict(os.environ) == before)\n"
)


def test_importing_leaves_the_environment_unchanged_with_a_dotenv_in_the_working_directory(tmp_path):
    (tmp_path / ".env").write_text(f"{PROBE}=1\n")

    result = subprocess.run([sys.executable, "-c", SCRIPT], cwd=tmp_path, capture_output=True, text=True)

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "True"
