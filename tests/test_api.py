import pytest
import requests

from syllabus_pull.api import get_json


class FakeResponse:
    def __init__(self, data, status=200):
        self._data, self.status = data, status

    def raise_for_status(self):
        if self.status >= 400:
            raise requests.HTTPError(f"{self.status} error")

    def json(self):
        return self._data


def test_returns_parsed_json_and_passes_kwargs(monkeypatch):
    seen = {}

    def fake_get(url, **kwargs):
        seen.update(url=url, **kwargs)
        return FakeResponse({"ok": True})

    monkeypatch.setattr(requests, "get", fake_get)
    result = get_json("https://x.test/a", headers={"h": "1"}, params={"p": 2})
    assert result == {"ok": True}
    assert seen == {"url": "https://x.test/a", "headers": {"h": "1"}, "params": {"p": 2}}


def test_prints_the_url(monkeypatch, capsys):
    monkeypatch.setattr(requests, "get", lambda url, **k: FakeResponse([]))
    get_json("https://x.test/printed")
    assert "https://x.test/printed" in capsys.readouterr().out


def test_raises_on_http_error(monkeypatch):
    monkeypatch.setattr(requests, "get", lambda url, **k: FakeResponse({}, 401))
    with pytest.raises(requests.HTTPError):
        get_json("https://x.test/a")
