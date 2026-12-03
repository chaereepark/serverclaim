"""Runs serverclaim as `python -m serverclaim`."""
# pylint: disable=invalid-name
import sys

from serverclaim import cli

sys.exit(cli.main() or 0)
