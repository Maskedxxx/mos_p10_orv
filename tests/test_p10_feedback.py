import json

from app import problems
from scripts import p10_feedback as notifier


def test_only_new_feedback_retries_failures_and_keeps_order(tmp_path, monkeypatch):
    monkeypatch.setattr(problems.config, "FEEDBACK_DIR", tmp_path)
    cursor = tmp_path / "telegram.json"

    def add(text, page):
        parts = page.strip("/").split("/")
        context = {}
        if len(parts) == 2 and parts[0] == "garant":
            context["chat_id"] = parts[1]
        if len(parts) == 2 and parts[0] == "run":
            context["run_id"] = parts[1]
        return problems.add_problem(problems.section_for_path(page), text, page=page, session="test", **context)

    assert add("Старое замечание", "/") == 1
    notifier.initialize(cursor)
    assert add("Замечание по беседе", "/garant/123") == 2
    assert add("Замечание по результату", "/run/456") == 3
    notifier.initialize(cursor)
    attempts = []
    outcomes = iter([True, False, True])

    def send(text):
        attempts.append(text)
        return next(outcomes)

    monkeypatch.setattr(notifier, "send", send)
    assert not notifier.deliver(cursor)
    assert json.loads(cursor.read_text())["last_delivered"] == 2
    assert len(problems.read_problems()) == 3
    assert notifier.deliver(cursor)
    assert notifier.deliver(cursor)
    assert len(attempts) == 3
    assert "№ 2" in attempts[0] and "Гарант-помощник" in attempts[0]
    assert "беседа 123" in attempts[0] and "Замечание по беседе" in attempts[0]
    assert "№ 3" in attempts[1] and attempts[1] == attempts[2]
    assert json.loads(cursor.read_text())["last_delivered"] == 3


def test_long_feedback_includes_number_and_where_to_read_full_text():
    text = notifier.message({"num": 4, "section": "Другое", "page": "/", "text": "а" * 4500})
    assert len(text) <= 3900
    assert "№ 4" in text and "Полный текст в P-10" in text and text.endswith("/feedback")
