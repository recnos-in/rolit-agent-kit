"""CLI-level errors map to exit codes in one place."""

from __future__ import annotations

EXIT_OK, EXIT_FAILED, EXIT_USAGE, EXIT_CONFIG = 0, 1, 2, 3


class CliError(Exception):
    exit_code = EXIT_FAILED


class UsageError(CliError):
    exit_code = EXIT_USAGE


class ConfigError(CliError):
    exit_code = EXIT_CONFIG
