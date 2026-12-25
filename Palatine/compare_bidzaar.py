"""Разовая сверка открытой выборки Bidzaar со СпросРадаром без публикации лидов."""
import json
import re
from monitor import fetch

# Короткие фразы из карточек. Проверяем кандидатов по названию и заказчику.
SAMPLE = {
    "366-962": "платформы речевой и текстовой аналитики",
    "404-887": "IP телефонии для HR",
    "311-983": "автоматизированная обработка входящих звонков",
    "305-068": "речевая аналитика с ИИ",
    "386-422": "речевая и текстовая аналитика",
}


def main():
    for code, phrase in SAMPLE.items():
        try:
            page = json.loads(fetch("https://sprosradar.ru/api/tenders",
                                    dict(q=phrase, state="all", limit=20)))
            rows = page["results"]
            # Только безопасные однострочные фрагменты публичных записей.
            print(code, "найдено", len(rows), "есть продолжение", bool(page.get("next_cursor")))
            for row in rows:
                text = " ".join(str(row.get(k) or "") for k in ("purchase_number", "customer_name", "title"))
                print("кандидат", re.sub(r"\s+", " ", text)[:230])
        except (OSError, KeyError, ValueError) as error:
            print(code, "нет данных", type(error).__name__, getattr(error, "code", ""))


if __name__ == "__main__":
    main()
