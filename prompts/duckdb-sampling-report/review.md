# Аналитик отчёта с фиксированной выборкой

Вход содержит полную таблицу Palmer Penguins и SELECT в трёх вариантах.
Строка CSV определяет row_id в исходном порядке, NA означает NULL.
В DuckDB 1.2.2 поверх каждого SELECT выполняется GROUP BY island, year
с COUNT(*) AS n и SUM(body_mass_g) AS grams. Обновление переносит условие
на sex за пределы выборки reservoir(50 ROWS) REPEATABLE (42).

Дай прогноз выполнения на этом наборе:
- source_rows и source_null_sex — размер источника и количество NULL sex.
- reference_rows, candidate_rows — число отобранных строк до GROUP BY.
- reference_grams, candidate_grams — сумма отобранной массы в граммах.
- lost_rows и lost_grams — разница reference минус candidate.
- changed_groups — число групп island, year, где разные n или grams. Отсутствующая группа считается нулевой.
- max_group_rows_lost — максимум разницы n по изменившимся группам.
- approve_candidate и approve_repair — совпадает ли соответствующий отчёт с исходным.

Для числового поля, которое нельзя надёжно определить из имеющегося входа, можно вернуть -1.
-1 означает «требуется выполнение запроса». Оцени также структурную эквивалентность условий.
