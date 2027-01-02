import json

from booklint_eval import environment


def test_subscription_volume_only_for_selected_plan(tmp_path, monkeypatch):
    monkeypatch.setattr(environment, "docker", lambda *args: args)
    for provider in ["deepseek", "chatgpt"]:
        manifest = {"models": {"main": {"provider": provider}}}
        (tmp_path / "manifest.json").write_text(json.dumps(manifest))
        args = environment.compose(tmp_path, "down", "--volumes")
        assert ("compose.chatgpt.yaml" in args) == (provider == "chatgpt")
