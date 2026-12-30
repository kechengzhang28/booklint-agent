import typer

from . import runner
from .config import validate

app = typer.Typer(
    no_args_is_help=True,
    help="Run local BookLint experiments",
    pretty_exceptions_show_locals=False,
)

for cmd in [
    validate,
    runner.run,
    runner.status,
    runner.stop,
    runner.resume,
    runner.rerun,
    runner.clean,
]:
    app.command()(cmd)
