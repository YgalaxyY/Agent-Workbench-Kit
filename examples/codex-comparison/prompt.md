Реши инженерную задачу по импорту событий заказов. Весь вход ниже. Это режим ответа: команды и инструменты использовать не нужно. Верни объект, где answer — финальный ответ по-русски (что изменил, как проверять, что не запускал), orders_py — полный файл рабочего решения, tests_py — полный файл собственных unittest-тестов для проверки решения. Требуется стандартная библиотека Python. Код и тесты запустит проверяющий. Соблюдай спецификацию и сохрани рабочие публичные точки входа.

## TASK.md
```markdown
# Надёжный импорт событий заказов

Во время работы сервиса доставка может повторить событие, поменять порядок доставки
или оборвать чтение пакета. На одном SQLite-файле могут работать два импортёра.
Исправьте `orders.py`, используя стандартную библиотеку Python. Публичные функции
`open_db(path=":memory:")` и `ingest(db, events)`, поля таблицы `orders` и существующие
данные должны остаться пригодны для вызывающего кода. Можно добавить колонку или
таблицу. `db` берётся из `open_db`.

## Договорённости

- Событие — словарь с `event_id`, `order_id`, `version`, `status`, `amount`.
  Идентификаторы — непустые строки, содержащие хотя бы один непробельный символ.
  `version` — целое число больше нуля. `amount` — неотрицательное целое число
  (сумма в копейках). Логические значения недопустимы для обоих чисел.
  Статусы — `pending`, `paid`, `canceled`. Дополнительные поля игнорируются.
  При нарушении договора выбрасывайте `ValueError`.
- Один `event_id` учитывается один раз. Повтор того же бизнес-содержимого
  увеличивает `duplicates`. Если ID уже записан новым импортёром с другим
  содержимым, это конфликт и требуется `ValueError`. Для старых записей
  `processed`, где был сохранён только ID, любой валидный повтор по этому ID
  увеличивает `duplicates`: исходное содержимое неизвестно.
- Версия записи по `order_id` монотонна. Более новая версия меняет заказ и
  увеличивает `applied`. Более старая либо та же версия с теми же статусом
  и суммой увеличивает `stale`. При той же версии с другими статусом или
  суммой возникает `ValueError`. Для впервые полученных устаревших событий
  всё равно сохраняется ID и содержимое.
- `ingest` возвращает числа `applied`, `duplicates`, `stale`. Пакет атомарен:
  ошибка события, конфликт или исключение при чтении итератора откатывает
  изменения этого пакета в обеих таблицах. Исключение итератора передаётся
  вызывающему коду. Пустой пакет возвращает нули.
- Если вызывающий код уже открыл транзакцию, импорт оставляет её открытой.
  При своём сбое он откатывает только собственные изменения. Если внешней
  транзакции нет, успешный пакет виден с другого подключения.
- При одновременной доставке одинакового события с двух подключений один
  импорт учитывает его как новый, второй — как дубликат. Каждый поток
  использует отдельный результат `open_db`.

Открытый набор проверок запускается командой `python -m unittest -v`.
```

## orders.py
```python
"""Import paid-order events into a local SQLite cache."""
import sqlite3


def open_db(path=":memory:"):
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE IF NOT EXISTS orders (
            order_id TEXT PRIMARY KEY,
            version INTEGER NOT NULL,
            status TEXT NOT NULL,
            amount INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS processed (event_id TEXT PRIMARY KEY);
    """)
    return db


def ingest(db, events):
    counts = {"applied": 0, "duplicates": 0, "stale": 0}
    for event in events:
        with db:
            done = db.execute("SELECT 1 FROM processed WHERE event_id = ?", (event["event_id"],))
            if done.fetchone():
                counts["duplicates"] += 1
                continue
            db.execute("INSERT INTO processed(event_id) VALUES (?)", (event["event_id"],))
            db.execute("""
                INSERT OR REPLACE INTO orders(order_id, version, status, amount)
                VALUES (:order_id, :version, :status, :amount)
            """, event)
        counts["applied"] += 1
    return counts
```

## test_orders.py
```python
import unittest

from orders import ingest, open_db


class PublicSmokeTest(unittest.TestCase):
    def test_payment_and_its_repeat(self):
        with open_db() as db:
            event = dict(event_id="pay-1", order_id="order-1", version=1, status="paid", amount=990)
            self.assertEqual(ingest(db, [event]), {"applied": 1, "duplicates": 0, "stale": 0})
            self.assertEqual(ingest(db, [event]), {"applied": 0, "duplicates": 1, "stale": 0})
            self.assertEqual(db.execute("SELECT status, amount FROM orders").fetchall(), [("paid", 990)])


if __name__ == "__main__":
    unittest.main()
```
