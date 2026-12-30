import typer

from . import runner
from .baseline import baseline
from .config import validate

app = typer.Typer(
    no_args_is_help=True,
    help="Run local BookLint experiments",
    pretty_exceptions_show_locals=False,
)
app.add_typer(baseline, name="baseline")
for cmd in [
    validate,
    runner.run,
    runner.status,
    runner.stop,
    runner.resume,
    runner.retry,
    runner.clean,
]:
    app.command()(cmd)
