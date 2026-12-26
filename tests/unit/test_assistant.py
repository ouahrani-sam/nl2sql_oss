import pytest

from services import assistant


@pytest.mark.parametrize("name", ["qwen2.5-coder:7b", "llama3.1", "hf.co/user/model:Q4_K_M", "user/model"])
def test_model_names(name):
    assert assistant.MODEL_NAME.fullmatch(name)


@pytest.mark.parametrize("name", ["", "../x", "a b", "a;b", "http://x", "a:b:c", "-x", "a/b/c/d", "x\n"])
def test_bad_model_names(name):
    assert not assistant.MODEL_NAME.fullmatch(name)
    with pytest.raises(assistant.AssistantError):
        assistant.choose(name if name.strip() == name else "a b", "local:x")


def test_users_are_told_about_the_first_download(monkeypatch):
    monkeypatch.setattr(assistant, "current_model", lambda: "a:1")
    monkeypatch.setattr(assistant, "_job", {"state": "downloading", "model": "a:1", "percent": 42})
    assert "42%" in assistant.unavailable_reason()
    monkeypatch.setattr(assistant, "_job", {"state": "downloading", "model": "b:1", "percent": 42})
    assert assistant.unavailable_reason() is None  # the current model keeps working


def test_the_model_in_use_cannot_be_removed(monkeypatch):
    monkeypatch.setattr(assistant, "current_model", lambda: "a")
    with pytest.raises(assistant.AssistantError):
        assistant.remove("a:latest", "local:x")
