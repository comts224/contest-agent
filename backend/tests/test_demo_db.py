"""시연 DB 도구의 이름 보호(DB 생성·연결 없음)."""

import pytest

import tools.demo_db as demo


def _set(monkeypatch, dev, test, name):
    monkeypatch.setattr(demo.config, "database_url", lambda: f"postgresql+psycopg://u:p@127.0.0.1:5432/{dev}")
    monkeypatch.setattr(demo.config, "test_database_url", lambda: f"postgresql+psycopg://u:p@127.0.0.1:5432/{test}")
    monkeypatch.setattr(demo, "DEMO_DB", name)


def test_demo_name_guards(monkeypatch):
    _set(monkeypatch, "contest_agent", "contest_agent_test", "contest_agent_demo")
    dev, d = demo._urls()
    assert dev.database == "contest_agent" and d.database == "contest_agent_demo" and d.password == "p"
    for dev_name, name in (("contest_agent", "contest_agent"), ("contest_agent", "contest_agent_test"),
                           ("contest_agent", "demo-db"), ("contest_agent_demo", "contest_agent_demo")):
        _set(monkeypatch, dev_name, "contest_agent_test", name)
        with pytest.raises(SystemExit):
            demo._urls()


def test_create_requires_yes(monkeypatch):
    _set(monkeypatch, "contest_agent", "contest_agent_test", "contest_agent_demo")
    monkeypatch.setattr(demo, "_exists", lambda dev: (_ for _ in ()).throw(AssertionError("DB에 접속하면 안 됨")))
    assert demo.create(False) == 2
