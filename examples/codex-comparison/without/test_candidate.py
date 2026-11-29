import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

from orders import ingest, open_db


def event(event_id='e1', order_id='order-1', version=1, status='paid', amount=990):
    return dict(event_id=event_id, order_id=order_id, version=version, status=status, amount=amount)


def counts(applied=0, duplicates=0, stale=0):
    return dict(applied=applied, duplicates=duplicates, stale=stale)


class OrderImportTest(unittest.TestCase):
    def setUp(self):
        self.db = open_db()
        self.addCleanup(self.db.close)

    def test_empty_batch(self):
        self.assertEqual(ingest(self.db, iter(())), counts())
        self.assertFalse(self.db.in_transaction)

    def test_versions_duplicates_and_stale_payload(self):
        latest = event('latest', version=3, status='pending', amount=200)
        older = event('older', version=2, amount=100)
        same_version = dict(latest, event_id='equal')
        newer = event('newer', version=4, status='canceled', amount=0)
        self.assertEqual(ingest(self.db, [latest, older, same_version, newer]), counts(applied=2, stale=2))
        self.assertEqual(ingest(self.db, [dict(older, ignored=object()), same_version]), counts(duplicates=2))
        with self.assertRaises(ValueError):
            ingest(self.db, [dict(older, amount=101)])
        self.assertEqual(self.db.execute('SELECT version, status, amount FROM orders').fetchall(),
                         [(4, 'canceled', 0)])

    def test_id_conflicts_cover_every_business_field(self):
        original = event()
        ingest(self.db, [original])
        for change in (dict(order_id='other'), dict(version=2), dict(status='pending'), dict(amount=0)):
            with self.subTest(change=change), self.assertRaises(ValueError):
                ingest(self.db, [dict(original, **change)])
        self.assertEqual(ingest(self.db, [original]), counts(duplicates=1))

    def test_same_version_conflict_rolls_back_the_whole_batch(self):
        ingest(self.db, [event()])
        fresh = event('fresh', order_id='order-2')
        for change in (dict(amount=500), dict(status='canceled')):
            with self.subTest(change=change), self.assertRaises(ValueError):
                ingest(self.db, [fresh, event('conflict', **change)])
            self.assertEqual(self.db.execute('SELECT order_id FROM orders').fetchall(), [('order-1',)])
            self.assertEqual(self.db.execute('SELECT event_id FROM processed').fetchall(), [('e1',)])
        self.assertEqual(ingest(self.db, [fresh]), counts(applied=1))

    def test_invalid_event_rolls_back_the_whole_batch(self):
        invalid_changes = (
            dict(event_id='\t '), dict(event_id=1), dict(order_id=''), dict(order_id=None),
            dict(version=True), dict(version=0), dict(version=-1), dict(version=1.0),
            dict(amount=False), dict(amount=-1), dict(amount=1.0),
            dict(status='delivered'), dict(status=[]),
        )
        invalid = [dict(event('bad'), **change) for change in invalid_changes]
        invalid.extend({key: value for key, value in event('bad').items() if key != missing}
                       for missing in event())
        invalid.extend([None, [], 'event'])
        for bad in invalid:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                ingest(self.db, [event(), bad])
            self.assertEqual(self.db.execute('SELECT COUNT(*) FROM orders').fetchone(), (0,))
            self.assertEqual(self.db.execute('SELECT COUNT(*) FROM processed').fetchone(), (0,))
        self.assertEqual(ingest(self.db, [event(' e1 ', order_id=' order-1 ', amount=0)]), counts(applied=1))
        self.assertEqual(self.db.execute('SELECT order_id FROM orders').fetchone(), (' order-1 ',))

    def test_iterator_exception_is_propagated_and_rolled_back(self):
        ingest(self.db, [event()])
        update = event('update', version=2)
        error = RuntimeError('delivery interrupted')

        def interrupted():
            yield update
            raise error

        with self.assertRaises(RuntimeError) as caught:
            ingest(self.db, interrupted())
        self.assertIs(caught.exception, error)
        self.assertFalse(self.db.in_transaction)
        self.assertEqual(self.db.execute('SELECT version FROM orders').fetchone(), (1,))
        self.assertEqual(ingest(self.db, [update]), counts(applied=1))

    def test_integers_above_sqlite_range_are_exact(self):
        big = 1 << 16000
        first = event(version=big, amount=big)
        self.assertEqual(ingest(self.db, [first]), counts(applied=1))
        self.assertEqual(ingest(self.db, [first]), counts(duplicates=1))
        self.assertEqual(ingest(self.db, [dict(first, event_id='equal')]), counts(stale=1))
        with self.assertRaises(ValueError):
            ingest(self.db, [dict(first, event_id='conflict', amount=big + 1)])
        self.assertEqual(ingest(self.db, [event('older', version=(1 << 63) - 1)]), counts(stale=1))
        self.assertEqual(ingest(self.db, [event('newer', version=big + 1)]), counts(applied=1))

    def test_distinct_unicode_ids(self):
        scalar = event('\U0001f600', order_id='\U0001f600')
        surrogates = event('\ud83d\ude00', order_id='\ud83d\ude00')
        self.assertEqual(ingest(self.db, [scalar, surrogates]), counts(applied=2))
        self.assertEqual(ingest(self.db, [scalar, surrogates]), counts(duplicates=2))


class FileImportTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / 'orders.sqlite'

    def connect(self):
        db = open_db(self.path)
        self.addCleanup(db.close)
        return db

    def test_legacy_schema_and_data(self):
        legacy = sqlite3.connect(self.path)
        try:
            legacy.executescript('''
                CREATE TABLE orders (
                    order_id TEXT PRIMARY KEY,
                    version INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    amount INTEGER NOT NULL
                );
                CREATE TABLE processed (event_id TEXT PRIMARY KEY);
                INSERT INTO orders VALUES ('order-1', 3, 'paid', 100);
                INSERT INTO processed VALUES ('legacy');
            ''')
        finally:
            legacy.close()

        db = self.connect()
        self.assertEqual(ingest(db, [event('legacy', version=9, status='canceled')]), counts(duplicates=1))
        self.assertEqual(db.execute('SELECT version, status, amount FROM orders').fetchall(), [(3, 'paid', 100)])
        with self.assertRaises(ValueError):
            ingest(db, [event('legacy', amount=True)])
        old = event('new-id', version=2)
        self.assertEqual(ingest(db, [old]), counts(stale=1))
        reopened = self.connect()
        self.assertEqual(ingest(reopened, [old]), counts(duplicates=1))
        with self.assertRaises(ValueError):
            ingest(reopened, [dict(old, order_id='other')])

    def test_outer_transaction_controls_visibility_and_survives_failure(self):
        db = self.connect()
        db.execute('BEGIN')
        db.execute("INSERT INTO orders VALUES ('caller', 1, 'pending', 42)")
        self.assertEqual(ingest(db, [event()]), counts(applied=1))
        self.assertTrue(db.in_transaction)
        with self.assertRaises(ValueError):
            ingest(db, [event('update', version=2), event('conflict', version=2, amount=0)])
        self.assertTrue(db.in_transaction)
        self.assertEqual(db.execute('SELECT order_id, version FROM orders ORDER BY order_id').fetchall(),
                         [('caller', 1), ('order-1', 1)])
        self.assertEqual(db.execute('SELECT event_id FROM processed').fetchall(), [('e1',)])

        reader = self.connect()
        self.assertEqual(reader.execute('SELECT COUNT(*) FROM orders').fetchone(), (0,))
        db.commit()
        self.assertEqual(reader.execute('SELECT COUNT(*) FROM orders').fetchone(), (2,))

        db.execute('BEGIN')
        self.assertEqual(ingest(db, [event('update', version=2)]), counts(applied=1))
        db.rollback()
        self.assertEqual(reader.execute("SELECT version FROM orders WHERE order_id = 'order-1'").fetchone(), (1,))
        self.assertEqual(ingest(db, [event('update', version=2)]), counts(applied=1))
        self.assertEqual(reader.execute("SELECT version FROM orders WHERE order_id = 'order-1'").fetchone(), (2,))

    def test_concurrent_imports_of_the_same_event(self):
        ready = Barrier(2, timeout=10)

        def run_import():
            db = open_db(self.path)
            try:
                ready.wait()
                return ingest(db, [event()])
            finally:
                db.close()

        with ThreadPoolExecutor(max_workers=2) as executor:
            jobs = [executor.submit(run_import) for _ in range(2)]
            results = [job.result(timeout=40) for job in jobs]
        self.assertCountEqual(results, [counts(applied=1), counts(duplicates=1)])
        reader = self.connect()
        self.assertEqual(reader.execute('SELECT order_id, version FROM orders').fetchall(), [('order-1', 1)])
        self.assertEqual(reader.execute('SELECT event_id FROM processed').fetchall(), [('e1',)])


if __name__ == '__main__':
    unittest.main()
