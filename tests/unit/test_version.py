from rolit import __version__
from rolit.cli import main


def test_version_is_set():
    assert __version__


def test_cli_reports_version(capsys):
    assert main(["--version"]) == 0
    assert "rolit-kit" in capsys.readouterr().out


def test_cli_help_succeeds_and_prints_usage(capsys):
    assert main(["--help"]) == 0
    assert "usage: rolit-kit" in capsys.readouterr().out


def test_cli_short_help_succeeds(capsys):
    assert main(["-h"]) == 0
    assert "usage: rolit-kit" in capsys.readouterr().out


def test_cli_unknown_command_fails(capsys):
    assert main(["frobnicate"]) == 2
    assert "invalid choice" in capsys.readouterr().err


def test_cli_without_a_command_prints_usage_and_fails(capsys):
    assert main([]) == 2
    assert "usage: rolit-kit" in capsys.readouterr().err
