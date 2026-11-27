"""Среднемесячная зарплата по Москве из публичной таблицы ЕМИСС 57824."""
import json
from html import unescape
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import ProxyHandler, Request, build_opener

ACTIVITIES = {key: unescape(label) for key, label in
              json.loads(Path(__file__).with_name("emiss_activities.json").read_text()).items()}
PAGE = "https://www.fedstat.ru/indicator/57824"


def salary(activity: str, calculation_year: int) -> tuple[float, str]:
    if activity not in ACTIVITIES or calculation_year not in range(2018, date.today().year + 2):
        raise ValueError("Выберите год и вид деятельности.")
    year = calculation_year - 1
    payload = urlencode({
        "lineObjectIds": ["0", "30611", "57940", "57940", "33560"],
        "columnObjectIds": ["57831", "3"],
        "selectedFilterIds": ["0_57824", f"3_{year}", "30611_950351", "33560_1540286",
                              "57831_1688506", f"57940_{activity}"],
    }, doseq=True).encode()
    request = Request("https://www.fedstat.ru/indicator/dataGrid.do?id=57824", data=payload,
                      headers={"Referer": PAGE})
    try:
        with build_opener(ProxyHandler({})).open(request, timeout=15) as response:
            rows = json.load(response)["results"]
        matches = [v for row in rows if row["dim30611"] == "рубль" and row["dim33560"] == "январь-декабрь"
                   and unescape(row["dim57940"]).strip().casefold() == ACTIVITIES[activity].casefold()
                   for k, v in row.items() if k.startswith(f"dim1688506_{year}_") and v not in (None, "")]
        if len(matches) != 1:
            raise LookupError
        number = Decimal(str(matches[0]).replace(",", "."))
        if not number.is_finite() or number <= 0:
            raise LookupError
    except (OSError, ValueError, AttributeError, TypeError, InvalidOperation, LookupError) as exc:
        raise ValueError("Не удалось получить зарплату для выбранной отрасли и года. Можно ввести сумму вручную.") from exc
    return float(number), f"ЕМИСС № 57824 · Москва · {ACTIVITIES[activity]} · январь–декабрь {year} · предварительные данные"
