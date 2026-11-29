# Подборка инструментов

В поставляемом снимке **36 карточек**, из них **33 с редакционными пояснениями**. Пояснения и проверенные прямые адреса хранятся в [registry/catalog.json](../registry/catalog.json). Карточки группируются по задачам, таким как разработка, исследование, обучение и работа с документами.

Команда `catalog` ищет по названию, ID, теме и разделу. Команда `query` использует те же карточки при подборе процедуры.

```text
python -B -X utf8 tools/agent_context.py catalog "Ruff"
python -B -X utf8 tools/agent_context.py catalog --topic study
python -B -X utf8 tools/agent_context.py query "Научи меня читать NumPy broadcasting"
```

## Обновление

```text
python -B -X utf8 tools/agent_context.py status
python -B -X utf8 tools/agent_context.py sync
python -B -X utf8 tools/agent_context.py sync --snapshot
```

Публичный JSON Bookmarkcore служит источником метаданных. Обновление отбирает известные ID, обрабатывает название, рубрику, дату и темы. Редактор может добавить нужный инструмент с практическим пояснением в `registry/catalog.json`. Для новых сторонних инструментов сначала проверьте назначение, первоисточник и доступность.

`sync` записывает локальный кэш в `.workbench/`. `sync --snapshot` обновляет поставляемый [снимок](../registry/snapshot.json). При сбое запроса `query --refresh` и `catalog --refresh` используют последнюю доступную проверенную копию.

Запись в подборке помогает выбрать кандидатуру. Условия использования и возможности проверяются у поставщика и в текущем клиенте.
