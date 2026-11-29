"""Import order events into a local SQLite cache."""
import sqlite3


_EVENT_FIELDS = ("event_id", "order_id", "version", "status", "amount")
_STATUSES = ("pending", "paid", "canceled")
_MAX_SQLITE_INTEGER = (1 << 63) - 1
_INTEGER_TAG = b"order-event:int\x00"
_ID_TAG = b"order-event:id\x00"


def _sql_integer(value):
    if value <= _MAX_SQLITE_INTEGER:
        return value
    size = (value.bit_length() + 7) // 8
    return _INTEGER_TAG + value.to_bytes(size, "big")


def _python_integer(value):
    if isinstance(value, bytes) and value.startswith(_INTEGER_TAG):
        return int.from_bytes(value[len(_INTEGER_TAG):], "big")
    return value


def _sql_id(value):
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        # SQLite's Python binding cannot bind lone surrogates as TEXT.
        return _ID_TAG + value.encode("utf-8", errors="surrogatepass")
    return value


def _read_row(cursor, row):
    values = list(row)
    for index, column in enumerate(cursor.description):
        name = column[0]
        value = values[index]
        if name in ("version", "amount"):
            values[index] = _python_integer(value)
        elif name in ("order_id", "event_id"):
            if isinstance(value, bytes) and value.startswith(_ID_TAG):
                values[index] = value[len(_ID_TAG):].decode(
                    "utf-8", errors="surrogatepass"
                )
    return tuple(values)


def open_db(path=":memory:"):
    db = sqlite3.connect(path)
    try:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS orders (
                order_id TEXT PRIMARY KEY,
                version INTEGER NOT NULL,
                status TEXT NOT NULL,
                amount INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS processed (event_id TEXT PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS processed_payloads (
                event_id TEXT PRIMARY KEY,
                order_id TEXT NOT NULL,
                version INTEGER NOT NULL,
                status TEXT NOT NULL,
                amount INTEGER NOT NULL
            );
        """)
    except BaseException:
        db.close()
        raise
    db.row_factory = _read_row
    return db


def _validate_event(event):
    if not isinstance(event, dict):
        raise ValueError("event must be a dictionary")
    try:
        event_id, order_id, version, status, amount = (
            event[field] for field in _EVENT_FIELDS
        )
    except KeyError as exc:
        raise ValueError(f"missing event field: {exc.args[0]}") from exc

    for name, value in (("event_id", event_id), ("order_id", order_id)):
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{name} must be a nonblank string")
    if isinstance(version, bool) or not isinstance(version, int) or version <= 0:
        raise ValueError("version must be a positive integer")
    if isinstance(amount, bool) or not isinstance(amount, int) or amount < 0:
        raise ValueError("amount must be a nonnegative integer")
    if not isinstance(status, str) or status not in _STATUSES:
        raise ValueError("invalid status")
    return event_id, order_id, version, status, amount


def ingest(db, events):
    counts = {"applied": 0, "duplicates": 0, "stale": 0}
    cursor = db.cursor()
    cursor.row_factory = None
    try:
        # Releasing the outermost savepoint commits. Inside a caller's
        # transaction, releasing it leaves that transaction open.
        cursor.execute("SAVEPOINT order_import")
        try:
            for event in events:
                event_id, order_id, version, status, amount = _validate_event(event)
                event_key = _sql_id(event_id)
                order_key = _sql_id(order_id)
                stored_version = _sql_integer(version)
                stored_amount = _sql_integer(amount)
                payload = (order_key, stored_version, status, stored_amount)

                # Write before reading so concurrent importers serialize the
                # claim and the subsequent checks against the order.
                cursor.execute("""
                    INSERT INTO processed(event_id) VALUES (?)
                    ON CONFLICT(event_id) DO NOTHING
                """, (event_key,))
                if cursor.rowcount == 0:
                    previous = cursor.execute("""
                        SELECT order_id, version, status, amount
                        FROM processed_payloads WHERE event_id = ?
                    """, (event_key,)).fetchone()
                    if previous is not None and previous != payload:
                        raise ValueError(f"conflicting content for event {event_id!r}")
                    counts["duplicates"] += 1
                    continue

                current = cursor.execute("""
                    SELECT version, status, amount FROM orders WHERE order_id = ?
                """, (order_key,)).fetchone()
                if current is None or version > _python_integer(current[0]):
                    cursor.execute("""
                        INSERT INTO orders(order_id, version, status, amount)
                        VALUES (?, ?, ?, ?)
                        ON CONFLICT(order_id) DO UPDATE SET
                            version = excluded.version,
                            status = excluded.status,
                            amount = excluded.amount
                    """, payload)
                    counts["applied"] += 1
                else:
                    if (version == _python_integer(current[0])
                            and (status, stored_amount) != current[1:]):
                        raise ValueError(
                            f"conflicting content for order {order_id!r} at the same version"
                        )
                    counts["stale"] += 1

                cursor.execute("""
                    INSERT INTO processed_payloads(event_id, order_id, version, status, amount)
                    VALUES (?, ?, ?, ?, ?)
                """, (event_key, *payload))
            cursor.execute("RELEASE SAVEPOINT order_import")
        except BaseException:
            if db.in_transaction:
                cursor.execute("ROLLBACK TO SAVEPOINT order_import")
                cursor.execute("RELEASE SAVEPOINT order_import")
            raise
    finally:
        cursor.close()
    return counts
