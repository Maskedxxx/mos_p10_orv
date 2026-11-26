from datetime import datetime, timedelta

from scripts import p10_health as health


def test_incident_confirms_repeats_and_recovers():
    item = {}
    health.record(item, "нет ответа", 100)
    assert health.incident("Сайт", item, 100) is None
    health.record(item, "нет ответа", 160)
    assert health.incident("Сайт", item, 160).startswith("🔴 Сбой")
    health.alert_sent(item, 160)
    assert health.incident("Сайт", item, 161) is None
    assert health.incident("Сайт", item, 160 + 3 * 3600).startswith("🔴 Сбой продолжается")
    health.record(item, None, 280)
    health.record(item, None, 340)
    assert "3 мин." in health.incident("Сайт", item, 340)
    health.alert_sent(item, 340)
    assert health.incident("Сайт", item, 341) is None


def test_recovery_survives_telegram_delivery_failure():
    item = {}
    health.record(item, "нет ответа", 100)
    health.record(item, "нет ответа", 160)
    health.record(item, None, 280)
    assert "Сбой в P-10 уже устранён" in health.incident("Сайт", item, 280)
    assert "нет ответа" in health.incident("Сайт", item, 340)


def test_reports_once_and_retries_delivery_without_repeating_slow_checks(tmp_path, monkeypatch):
    sent = []
    executions = []
    outcomes = iter([False, True])

    def check():
        executions.append("Codex")
        return None

    def send(text):
        sent.append(text)
        return next(outcomes)

    monkeypatch.setattr(health, "CHECKS", {"Codex": (check, 3600)})
    monkeypatch.setattr(health, "send", send)
    state = tmp_path / "state.json"
    morning = datetime(2026, 11, 25, 9, 0, tzinfo=health.MOSCOW)
    health.cycle(state, morning - timedelta(minutes=1))
    assert len(sent) == 0 and len(executions) == 1
    for minute in (0, 1, 2):
        health.cycle(state, morning + timedelta(minutes=minute))
    assert len(sent) == 2 and all("✅ Проверки P-10 в норме" in text for text in sent)
    assert len(executions) == 2


def test_unhealthy_report_names_failing_check(tmp_path, monkeypatch):
    sent = []
    monkeypatch.setattr(health, "CHECKS", {"ГАРАНТ в браузере": (lambda: "нужен повторный вход", 900)})
    monkeypatch.setattr(health, "send", lambda text: sent.append(text) or True)
    health.cycle(tmp_path / "state.json", datetime(2026, 11, 25, 9, 0, tzinfo=health.MOSCOW))
    assert len(sent) == 1
    assert "⚠️" in sent[0]
    assert "ГАРАНТ в браузере — нужен повторный вход" in sent[0]
