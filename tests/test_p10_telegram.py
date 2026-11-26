from copy import deepcopy

import pytest

from scripts import p10_telegram as tg


def sample(**fields):
    return {"message_id": 12, "date": 1000, "from": {"id": 111, "is_bot": False},
            "chat": {"id": 111, "type": "private"}, "text": "разбери", **fields}


def state():
    return {"references": {}, "topics": {}, "queue": []}


@pytest.mark.parametrize("message", [
    sample(**{"from": {"id": 444, "is_bot": False}}),
    sample(chat={"id": 444, "type": "private"}),
    sample(chat={"id": 111, "type": "group"}),
    sample(**{"from": {"id": 111, "is_bot": True}}),
    sample(forward_origin={"type": "user"}),
    sample(date=300),
    sample(text=""),
])
def test_owner_only_and_fresh_personal_messages(message):
    assert tg.owner_message({"message": message}, 111, 111, 1000) is None


def test_feedback_thread_continues_and_update_is_not_duplicated():
    record = state()
    first = sample(reply_to_message={"message_id": 1, "from": {"id": 333},
                                     "text": "💬 P-10 · Новое замечание № 7\nДанные."})
    assert tg.owner_message({"message": first}, 111, 111, 1000) == first
    tg.enqueue(record, first, 333)
    tg.enqueue(record, deepcopy(first), 333)
    record["references"]["99"] = "feedback:7"
    tg.enqueue(record, sample(message_id=13, reply_to_message={"message_id": 99}), 333)
    assert [job["topic"] for job in record["queue"]] == ["feedback:7", "feedback:7"]
    assert record["topics"]["feedback:7"]["event"] == {"feedback": 7}
    tg.enqueue(record, sample(message_id=14, text="/new Другой вопрос"), 333)
    assert record["queue"][-1]["topic"] == "task:14"


def test_write_requires_both_flag_and_owner_command(monkeypatch):
    calls = []
    monkeypatch.setattr(tg, "evidence", lambda event: event)
    monkeypatch.setattr(tg.p10_telegram_agent, "turn", lambda *args: calls.append(args) or ("ответ", "id"))
    assert tg.work({"text": "/dev измени файл"}, {}, False)[1] is None
    assert not calls
    tg.work({"text": "исправь"}, {"session": "есть"}, True)
    tg.work({"text": "/dev измени файл"}, {"session": "есть"}, True)
    assert [call[-1] for call in calls] == [False, True]


def test_alert_queues_one_read_only_diagnosis(monkeypatch):
    checks = {"checks": {"ГАРАНТ API": {"failures": 2, "incident_start": 100, "incident_error": "нет ответа"},
                         "Codex": {"failures": 2, "incident_start": 100}}}
    monkeypatch.setattr(tg, "read_json", lambda path: checks)
    record = state()
    assert tg.add_diagnostics(record)
    assert not tg.add_diagnostics(record)
    assert len(record["queue"]) == 1
    assert record["topics"]["incident:ГАРАНТ API:100"]["event"]["cause"] == "нет ответа"


def test_operational_command_only_from_explicit_writable_mode(monkeypatch):
    calls = []
    monkeypatch.setattr(tg.p10_telegram_ops, "run", lambda *args: calls.append(args) or "OK")
    assert "выключены" in tg.work({"text": "/restart_prod"}, {}, False)[0]
    assert calls == []
    assert tg.work({"text": "/restart_dev"}, {}, True) == ("OK", None)
    assert calls == [("/restart_dev", "")]
    assert not tg.p10_telegram_ops.file_allowed("../../.env.secrets")
    assert not tg.p10_telegram_ops.file_allowed("app/.env")
    assert not tg.p10_telegram_ops.file_allowed("app")
    assert tg.p10_telegram_ops.file_allowed("app/web.py")


def test_deploy_checks_selected_commit_and_routes_to_prod(monkeypatch):
    ops = tg.p10_telegram_ops
    calls = []
    def git(root, *args):
        calls.append((root, *args))
        if args[:2] == ("rev-parse", "--verify"):
            return "abcd123" + "0" * 33
        if args == ("branch", "--show-current"):
            return "dev"
        return ""

    def restart(root, unit, port, *, before):
        assert (root, unit, port) == (ops.PROD, "p10-web.service", 8030)
        before()
        return "Прод перезапущен."

    monkeypatch.setattr(ops, "git", git)
    monkeypatch.setattr(ops, "restart", restart)
    assert "Укажите хеш" in ops.run("/deploy", "HEAD; echo anything")
    assert not calls
    assert "Коммит abcd123" in ops.run("/deploy", "abcd123")
    assert (ops.PROD, "merge-base", "--is-ancestor", "HEAD", "abcd123" + "0" * 33) in calls
    assert calls[-1] == (ops.PROD, "merge", "--ff-only", "abcd123" + "0" * 33)


def test_commit_and_push_only_the_requested_changes(tmp_path, monkeypatch):
    ops = tg.p10_telegram_ops
    dev = tmp_path / "dev"
    remote = tmp_path / "remote"
    remote.mkdir()
    dev.mkdir()
    monkeypatch.setattr(ops, "DEV", dev)
    ops.git(dev, "init", "-b", "dev")
    ops.git(dev, "config", "user.name", "P10 test")
    ops.git(dev, "config", "user.email", "p10@example.invalid")
    ops.git(remote, "init", "--bare")
    ops.git(dev, "remote", "add", "origin", str(remote))
    (dev / "README.md").write_text("начальное")
    (dev / "CHANGELOG.md").write_text("начальное")
    ops.git(dev, "add", "README.md", "CHANGELOG.md")
    ops.git(dev, "commit", "-m", "начальный")
    (dev / "README.md").write_text("нужная правка")
    (dev / "CHANGELOG.md").write_text("чужая правка")
    assert "Создан коммит" in ops.run("/commit", "README.md")
    head = ops.git(dev, "rev-parse", "HEAD")
    assert "отправлен" in ops.run("/push", head)
    assert ops.git(remote, "show", "refs/heads/dev:README.md") == "нужная правка"
    assert ops.git(remote, "show", "refs/heads/dev:CHANGELOG.md") == "начальное"
    assert (dev / "CHANGELOG.md").read_text() == "чужая правка"
