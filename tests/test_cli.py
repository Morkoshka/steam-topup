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


@pytest.mark.parametrize(
    "argv",
    [["run"], ["quote", "AK-47 | Redline (Field-Tested)", "--wallet", "RUB"], ["plan", "220", "USD"], ["collect"]],
)
def test_stubs_say_not_ready(tmp_path, capsys, argv):
    code = main(["--config", str(tmp_path / "none.toml"), "--env", str(tmp_path / "none.env"), *argv])
    assert code == 3
    assert "not implemented yet" in capsys.readouterr().err


def test_bad_config_exits_2(tmp_path, capsys):
    config = tmp_path / "config.toml"
    config.write_text('[general]\nlanguage = "de"\n', encoding="utf-8")
    assert main(["--config", str(config), "--env", str(tmp_path / "none.env"), "run"]) == 2
    assert "general.language" in capsys.readouterr().err
