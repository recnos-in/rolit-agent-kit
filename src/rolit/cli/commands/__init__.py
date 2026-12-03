"""Built-in commands. To add one: implement `Command` and append it to `COMMANDS`."""

from rolit.cli.commands.base import Command
from rolit.cli.commands.deploy import DeployCommand
from rolit.cli.commands.doctor import DoctorCommand
from rolit.cli.commands.evalcmd import EvalCommand
from rolit.cli.commands.init import InitCommand
from rolit.cli.commands.logs import LogsCommand
from rolit.cli.commands.new import NewCommand
from rolit.cli.commands.run import RunCommand

COMMANDS: list[Command] = [
    InitCommand(),
    NewCommand(),
    RunCommand(),
    EvalCommand(),
    DoctorCommand(),
    DeployCommand(),
    LogsCommand(),
]
