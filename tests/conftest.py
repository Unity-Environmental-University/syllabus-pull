import pytest

import main


@pytest.fixture(autouse=True)
def canvas(monkeypatch, tmp_path):
    """Point main at a fake Canvas instance and run each test in a scratch directory."""
    monkeypatch.setattr(main, "url", "https://canvas.test/api/v1")
    monkeypatch.setattr(main, "access_token", "tok")
    monkeypatch.setattr(main, "STATE_DIR", tmp_path / ".playwright-state")
    monkeypatch.chdir(tmp_path)


class FakeQuestion:
    def __init__(self, answer):
        self._answer = answer

    def ask(self):
        return self._answer


@pytest.fixture
def prompts(monkeypatch):
    """Queue answers for questionary prompts: prompts.select.append("x"), etc."""

    class Prompts:
        select, text, checkbox = [], [], []
        asked = []

    p = Prompts()
    p.select, p.text, p.checkbox, p.asked = [], [], [], []

    def make(kind, queue):
        def prompt(message, *args, **kwargs):
            p.asked.append((kind, message, args, kwargs))
            return FakeQuestion(queue.pop(0))

        return prompt

    monkeypatch.setattr(main.questionary, "select", make("select", p.select))
    monkeypatch.setattr(main.questionary, "text", make("text", p.text))
    monkeypatch.setattr(main.questionary, "checkbox", make("checkbox", p.checkbox))
    return p


@pytest.fixture
def api(monkeypatch):
    """Fake get_json. api.routes maps a URL suffix to a response (or an Exception to raise)."""

    class Api:
        routes = {}
        calls = []

    a = Api()
    a.routes, a.calls = {}, []

    def fake_get_json(url, **kwargs):
        a.calls.append((url, kwargs))
        for suffix, response in a.routes.items():
            if url.endswith(suffix):
                if isinstance(response, Exception):
                    raise response
                return response
        raise AssertionError(f"unexpected request: {url}")

    monkeypatch.setattr(main, "get_json", fake_get_json)
    return a
