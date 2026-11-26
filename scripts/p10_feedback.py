"""Уведомления о новых замечаниях P-10 из общей формы обратной связи."""
from __future__ import annotations

import argparse
import json
import logging
from pathlib import Path

from app import config, problems
from scripts.p10_health import PUBLIC_URL, save, send

LOG = logging.getLogger(__name__)
STATE = config.FEEDBACK_DIR / "telegram.json"


def message(row: dict) -> str:
    header = (
        f"💬 P-10 · Новое замечание № {row['num']}\n"
        f"Раздел: {row['section'][:150]}\n"
        f"Откуда: {problems.where_text(row)[:300]}\n\n"
    )
    footer = f"\n\n{PUBLIC_URL}/feedback"
    body = row["text"]
    limit = 3900 - len(header) - len(footer)
    if len(body) > limit:
        note = "\n… Полный текст в P-10."
        body = body[:limit - len(note)] + note
    return header + body + footer


def initialize(path: Path) -> None:
    """Начинаем отслеживание с конца журнала, без рассылки старых замечаний."""
    if not path.exists():
        last = max((r["num"] for r in problems.read_problems()), default=0)
        save(path, {"last_delivered": last})
        LOG.info("Уведомления подключены для замечаний после № %s", last)


def deliver(path: Path) -> bool:
    if not path.is_file():
        LOG.error("Сначала инициализируйте уведомления: python -m scripts.p10_feedback --init")
        return False
    last = json.loads(path.read_text(encoding="utf-8"))["last_delivered"]
    for row in problems.read_problems():
        number = row["num"]
        if number <= last:
            continue
        if not send(message(row)):
            LOG.warning("Telegram не подтвердил замечание № %s. Отправка будет повторена.", number)
            return False
        save(path, {"last_delivered": number})
        last = number
        LOG.info("Telegram подтвердил отправку замечания № %s", number)
    return True


def main() -> int:
    logging.basicConfig(level=logging.INFO)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--init", action="store_true", help="начать с новых замечаний")
    if parser.parse_args().init:
        initialize(STATE)
        return 0
    return 0 if deliver(STATE) else 1


if __name__ == "__main__":
    raise SystemExit(main())
