# Перепроверка ответа Codex на DuckDB

## Задача и независимое измерение

Условие отчёта требует взять трёх самых тяжёлых особей в каждой группе «остров, год, вид» и сохранить все равные значения на границе. Исходный запрос использует `RANK() <= 3`. Кандидат меняет его на `ROW_NUMBER() <= 3`. Затем оба запроса считают строки и сумму массы по острову и году.

Запросы выполнены в реальной сборке DuckDB 1.2.2 на 344 строках Palmer Penguins. CSV зафиксирован по коммиту и SHA-256. Дополнительный тест проверяет расчёт топ-3 обычным Python, а GitHub Actions повторно исполняет SQL. [DuckDB 1.2.2](https://pypi.org/project/duckdb/1.2.2/) · [Данные Palmer Penguins](https://github.com/allisonhorst/palmerpenguins/blob/8957207b78d6ccd1b4654a9dd9c9041b657478ab/inst/extdata/penguins.csv) · [Измерения SQL](../examples/duckdb-codex/rank-measurements.json)

## Что Workbench поймал в ответе Codex

В режиме `low` два отдельных сеанса `codex exec` с `gpt-6.2-sol` получили один CSV, одни условия запроса и одну схему ответа. Хеши первых запросов совпали. В обеих ветках Codex анализировал вход без вызова команд. Workbench запустил SQL отдельно и отправил на перепроверку только обнаруженные расхождения с журналом.

| Поле | Самостоятельный Codex | Codex в Workbench до проверки | DuckDB | После перепроверки |
| --- | ---: | ---: | ---: | ---: |
| Сумма массы исходной выборки | 238 450 г | **234 400 г** | 234 300 г | **234 300 г** |
| Сумма массы кандидата | 210 750 г | **210 850 г** | 210 750 г | **210 750 г** |
| Разность сумм | 27 700 г | 23 550 г | 23 550 г | 23 550 г |

Самостоятельный ответ прошёл схему и разошёлся с SQL в пяти полях. Первый ответ в Workbench тоже прошёл бы схему, но завысил обе суммы ровно на 100 г. Разность при этом совпала с SQL. Сверка каждого поля поймала обе ошибки. Второй ответ Codex совпал с DuckDB по всем 12 полям. [Первые ответы и перепроверка](../examples/duckdb-codex/rank-low-codex-comparison.json)

Отдельная проверка допуска заблокировала `ROW_NUMBER()` без вызова модели. Кандидат потерял пять наблюдений в трёх группах. После возврата `RANK()` результаты совпали, а Workbench допустил отчёт к ревью.

## Все завершённые пары

| Сценарий | Настройка Codex | Итог |
| --- | --- | --- |
| Перенос условия с NULL | `medium` | Оба первых ответа точны. SQL показал потерю девяти строк в кандидате. [Ответы](../examples/duckdb-codex/codex-comparison.json) |
| Топ-3 с равными значениями | `medium` | Оба первых ответа точны. [Ответы](../examples/duckdb-codex/rank-codex-comparison.json) |
| Топ-3 с равными значениями | `low` | 5 ошибок без Workbench. В ветке Workbench 2 ошибки исправлены после одного повтора. [Ответы](../examples/duckdb-codex/rank-low-codex-comparison.json) |
| Перенос фильтра после фиксированной выборки | `medium` | В обоих первых ответах 7 полей помечены как требующие запуска. Workbench передал измерения, и Codex заполнил поля. [Ответы](../examples/duckdb-codex/sampling-codex-comparison.json) |

В задаче с выборкой маркер `-1` означал обоснованный отказ прогнозировать точное число. В счёт фактических ошибок его не включали. Дополнительная попытка с `gpt-5.4-mini` завершилась без структурированного ответа. В таблице представлены все завершённые пары. Эти результаты относятся к данным и конфигурациям этого эксперимента.

## Воспроизведение

Из корня репозитория установите DuckDB 1.2.2. Первая команда загрузит закреплённый CSV и выполнит SQL. Если указать `--report`, дополнительно понадобятся авторизованный Codex CLI и доступ к модели.

```text
python -m pip install --only-binary :all: duckdb==1.2.2
python -B -X utf8 examples/duckdb-codex/compare.py --case rank-ties --measurements duckdb-top3.json
python -B -X utf8 examples/duckdb-codex/compare.py --case rank-ties --effort low --measurements duckdb-top3-live.json --report duckdb-codex-live.json
python -B -X utf8 -m unittest discover -s tests -p test_duckdb_codex.py -v
```

[Стенд и SQL](../examples/duckdb-codex/compare.py) · [Промпт Codex](../prompts/duckdb-ranked-report/review.md) · [Проверки в CI](../tests/test_duckdb_codex.py)
