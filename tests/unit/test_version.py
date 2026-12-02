from rolit import __version__
from rolit.cli import main


def test_version_is_set():
    assert __version__


def test_cli_reports_version(capsys):
    assert main(["--version"]) == 0
    assert "rolit-kit" in capsys.readouterr().out
