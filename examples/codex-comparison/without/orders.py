"""Import order events into a local SQLite cache."""

import json
import sqlite3


_STATUSES = ('pending', 'paid', 'canceled')
_SQLITE_INT_MAX = (1 << 63) - 1


def _has_payload(db):
    return any(column[1] == 'payload' for column in db.execute('PRAGMA table_info(processed)'))


def open_db(path=':memory:'):
    db = sqlite3.connect(path, timeout=30)
    try:
        # Existing databases can be opened while another connection is writing.
        if not _has_payload(db):
            with db:
                db.execute('BEGIN IMMEDIATE')
                db.execute('''
                    CREATE TABLE IF NOT EXISTS orders (
                        order_id TEXT PRIMARY KEY,
                        version INTEGER NOT NULL,
                        status TEXT NOT NULL,
                        amount INTEGER NOT NULL
                    )
                ''')
                db.execute('''
                    CREATE TABLE IF NOT EXISTS processed (
                        event_id TEXT PRIMARY KEY,
                        payload BLOB
                    )
                ''')
                # Another connection may have migrated the schema while we waited.
                if not _has_payload(db):
                    db.execute('ALTER TABLE processed ADD COLUMN payload BLOB')
    except BaseException:
        db.close()
        raise
    return db


def _validate(event):
    if not isinstance(event, dict):
        raise ValueError('event must be a dictionary')

    event_id = event.get('event_id')
    order_id = event.get('order_id')
    for name, value in (('event_id', event_id), ('order_id', order_id)):
        if not isinstance(value, str) or not str.strip(value):
            raise ValueError(f'{name} must be a non-blank string')

    version = event.get('version')
    amount = event.get('amount')
    for name, value, minimum in (('version', version, 1), ('amount', amount, 0)):
        if isinstance(value, bool) or not isinstance(value, int) or int.__int__(value) < minimum:
            raise ValueError(f'{name} must be an integer greater than or equal to {minimum}')

    status = event.get('status')
    if not isinstance(status, str) or str.__str__(status) not in _STATUSES:
        raise ValueError('invalid status')

    return (str.__str__(event_id), str.__str__(order_id), int.__int__(version),
            str.__str__(status), int.__int__(amount))


def _sqlite_id(value):
    try:
        value.encode('utf-8')
    except UnicodeEncodeError:
        return value.encode('utf-8', 'surrogatepass')
    return value


def _sqlite_integer(value):
    if value <= _SQLITE_INT_MAX:
        return value
    # INTEGER affinity would round an oversized decimal string to a REAL.
    return format(value, 'x').encode('ascii')


def _read_integer(value):
    if isinstance(value, bytes):
        return int(value, 16)
    return value


def _ingest_event(cursor, event):
    event_id, order_id, version, status, amount = _validate(event)
    payload = json.dumps(
        [order_id, format(version, 'x'), status, format(amount, 'x')],
        ensure_ascii=False,
    ).encode('utf-8', 'surrogatepass')
    event_key = _sqlite_id(event_id)

    # Take the write lock before reading either table. This also reserves the ID
    # of a stale event and lets the savepoint undo the reservation on conflict.
    cursor.execute('''
        INSERT INTO processed(event_id, payload) VALUES (?, ?)
        ON CONFLICT(event_id) DO NOTHING
    ''', (event_key, payload))
    if cursor.rowcount == 0:
        previous_payload, = cursor.execute(
            'SELECT payload FROM processed WHERE event_id = ?', (event_key,)
        ).fetchone()
        if previous_payload is not None and previous_payload != payload:
            raise ValueError(f'conflicting payload for event_id {event_id!r}')
        return 'duplicates'

    order_key = _sqlite_id(order_id)
    previous = cursor.execute(
        'SELECT version, status, amount FROM orders WHERE order_id = ?', (order_key,)
    ).fetchone()
    if previous is not None:
        old_version, old_status, old_amount = previous
        old_version = _read_integer(old_version)
        if version < old_version:
            return 'stale'
        if version == old_version:
            if status != old_status or amount != _read_integer(old_amount):
                raise ValueError(f'conflicting version for order_id {order_id!r}')
            return 'stale'

    cursor.execute('''
        INSERT INTO orders(order_id, version, status, amount) VALUES (?, ?, ?, ?)
        ON CONFLICT(order_id) DO UPDATE SET
            version = excluded.version,
            status = excluded.status,
            amount = excluded.amount
    ''', (order_key, _sqlite_integer(version), status, _sqlite_integer(amount)))
    return 'applied'


def ingest(db, events):
    counts = {'applied': 0, 'duplicates': 0, 'stale': 0}
    cursor = db.cursor()
    cursor.row_factory = None
    try:
        cursor.execute('SAVEPOINT ingest_batch')
        try:
            for event in events:
                counts[_ingest_event(cursor, event)] += 1
            cursor.execute('RELEASE SAVEPOINT ingest_batch')
        except BaseException:
            if db.in_transaction:
                cursor.execute('ROLLBACK TO SAVEPOINT ingest_batch')
                cursor.execute('RELEASE SAVEPOINT ingest_batch')
            raise
    finally:
        cursor.close()
    return counts
