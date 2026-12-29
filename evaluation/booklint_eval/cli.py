import typer

app = typer.Typer(no_args_is_help=True)


@app.callback()
def root():
    """Run local BookLint experiments."""


from .books import books

app.add_typer(books, name="books")
from .generate import generate

app.command()(generate)
from .config import validate

app.command()(validate)
from . import runner

for cmd in [
    runner.run,
    runner.status,
    runner.stop,
    runner.resume,
    runner.retry,
    runner.clean,
]:
    app.command()(cmd)
from .baseline import baseline

app.add_typer(baseline, name="baseline")
