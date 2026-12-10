import os
import subprocess
import sys
from pathlib import Path

import pytest

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
INSTALLER = REPOSITORY_ROOT / "install-linux.sh"
UNINSTALLER = REPOSITORY_ROOT / "uninstall-linux.sh"


def run_script(script: Path, env: dict[str, str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", str(script)],
        cwd=REPOSITORY_ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )


def test_linux_scripts_are_executable_and_versioned():
    assert os.access(INSTALLER, os.X_OK)
    assert os.access(UNINSTALLER, os.X_OK)
    assert 'VERSION="v1.0.0"' in INSTALLER.read_text(encoding="utf-8")


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux installer.")
def test_linux_installer_is_idempotent_and_uninstaller_preserves_user_data(tmp_path):
    support_dir = tmp_path / "share" / "audiobook-maker"
    venv_dir = support_dir / "venv"
    bin_dir = tmp_path / "bin"
    profile_path = tmp_path / ".profile"
    settings_file = tmp_path / "config" / "audiobook-maker" / "settings.json"
    settings_file.parent.mkdir(parents=True)
    settings_file.write_text('{"voice": "en-us"}\n', encoding="utf-8")
    profile_path.write_text("# existing profile\n", encoding="utf-8")

    env = os.environ.copy()
    env.update(
        {
            "AUDIOBOOK_MAKER_SKIP_PACKAGES": "1",
            "AUDIOBOOK_MAKER_SUPPORT_DIR": str(support_dir),
            "AUDIOBOOK_MAKER_VENV_DIR": str(venv_dir),
            "AUDIOBOOK_MAKER_BIN_DIR": str(bin_dir),
            "AUDIOBOOK_MAKER_PROFILE_PATH": str(profile_path),
            "AUDIOBOOK_MAKER_SOURCE_SPEC": str(REPOSITORY_ROOT),
            "PATH": "/usr/bin:/bin",
        }
    )

    for _ in range(2):
        result = run_script(INSTALLER, env)
        assert result.returncode == 0, result.stdout + result.stderr
        assert "INSTALLATION COMPLETE" in result.stdout

    assert (bin_dir / "audiobook").is_symlink()
    assert (bin_dir / "audiobook-web").is_symlink()
    assert profile_path.read_text(encoding="utf-8").count("Audiobook Maker managed PATH >>>") == 1

    result = run_script(UNINSTALLER, env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert not (bin_dir / "audiobook").exists()
    assert not (bin_dir / "audiobook-web").exists()
    assert not venv_dir.exists()
    assert profile_path.read_text(encoding="utf-8") == "# existing profile\n"
    assert settings_file.exists()
