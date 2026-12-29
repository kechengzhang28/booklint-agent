import typer

from . import runner
from .baseline import baseline
from .books import books
from .config import validate
from .generate import generate

app = typer.Typer(
    no_args_is_help=True,
    help="Run local BookLint experiments",
    pretty_exceptions_show_locals=False,
)
app.add_typer(books, name="books")
app.add_typer(baseline, name="baseline")
for cmd in [
    generate,
    validate,
    runner.run,
    runner.status,
    runner.stop,
    runner.resume,
    runner.retry,
    runner.clean,
]:
    app.command()(cmd)
