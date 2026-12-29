import typer
app=typer.Typer(no_args_is_help=True)
@app.callback()
def root():
    """Run local BookLint experiments."""
