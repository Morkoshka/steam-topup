import subprocess
import sys
from pathlib import Path

import pytest

from steam_topup.cli import COMMANDS, build_parser, main

ROOT = Path(__file__).resolve().parent.parent


def test_help_lists_commands(capsys):
    with pytest.raises(SystemExit) as e:
        build_parser().parse_args(["--help"])
    assert e.value.code == 0
    out = capsys.readouterr().out
    for name in COMMANDS:
        assert name in out


def test_module_entry_point():
    result = subprocess.run(
        [sys.executable, "-m", "steam_topup", "--help"], cwd=ROOT, capture_output=True, text=True, check=True
    )
    assert "quote" in result.stdout


def test_run_needs_the_bot_secrets(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("BOT_TOKEN", raising=False)
    monkeypatch.delenv("OWNER_ID", raising=False)
    code = main(["--config", str(tmp_path / "none.toml"), "--env", str(tmp_path / "none.env"), "run"])
    assert code == 2
    assert "BOT_TOKEN and OWNER_ID must be set in .env" in capsys.readouterr().err


def test_bad_config_exits_2(tmp_path, capsys):
    config = tmp_path / "config.toml"
    config.write_text('[general]\nlanguage = "de"\n', encoding="utf-8")
    assert main(["--config", str(config), "--env", str(tmp_path / "none.env"), "run"]) == 2
    assert "general.language" in capsys.readouterr().err
