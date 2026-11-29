"""Blind, product-level checks for the SQLite import assignment."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import json
import sqlite3
import sys
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest

sys.path.insert(0, str(Path(sys.argv.pop(1)).resolve()))
from orders import ingest, open_db


def event(event_id="e-1", order_id="o-1", version=1, status="paid", amount=990, **extra):
    return dict(event_id=event_id, order_id=order_id, version=version, status=status, amount=amount, **extra)


def counts(applied=0, duplicates=0, stale=0):
    return dict(applied=applied, duplicates=duplicates, stale=stale)


def order_rows(db):
    return db.execute("SELECT order_id, version, status, amount FROM orders ORDER BY order_id").fetchall()


def processed_ids(db):
    return [record[0] for record in db.execute("SELECT event_id FROM processed ORDER BY event_id")]


class ImportContract(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "test.db"
        self.db = open_db(self.path)
        self.addCleanup(self.db.close)

    def test_public_payment_and_duplicate(self):
        self.assertEqual(ingest(self.db, [event()]), counts(applied=1))
        self.assertEqual(ingest(self.db, [event()]), counts(duplicates=1))
        self.assertEqual(order_rows(self.db), [("o-1", 1, "paid", 990)])

    def test_committed_package_is_visible_to_another_connection(self):
        self.assertEqual(ingest(self.db, [event()]), counts(applied=1))
        with closing(sqlite3.connect(self.path)) as reader:
            self.assertEqual(order_rows(reader), [("o-1", 1, "paid", 990)])

    def test_stale_event_is_registered_but_cannot_overwrite(self):
        e1 = event("old", version=1)
        e2 = event("new", version=2, status="canceled", amount=0)
        self.assertEqual(ingest(self.db, [e2, e1, e1]), counts(applied=1, duplicates=1, stale=1))
        self.assertEqual(order_rows(self.db), [("o-1", 2, "canceled", 0)])
        self.assertEqual(processed_ids(self.db), ["new", "old"])

    def test_same_version_with_same_state_is_stale(self):
        self.assertEqual(ingest(self.db, [event("e1"), event("e2")]), counts(applied=1, stale=1))

    def test_same_version_conflict_is_atomic(self):
        ingest(self.db, [event("keep")])
        with self.assertRaises(ValueError):
            ingest(self.db, [event("first", "order-2"), event("conflict", amount=1)])
        self.assertEqual(order_rows(self.db), [("o-1", 1, "paid", 990)])
        self.assertEqual(processed_ids(self.db), ["keep"])

    def test_same_event_id_conflict_under_modified_order_rolls_back(self):
        ingest(self.db, [event("keep")])
        with self.assertRaises(ValueError):
            ingest(self.db, [event("first", "order-2"), event("keep", "order-9")])
        self.assertEqual(processed_ids(self.db), ["keep"])
        self.assertEqual(order_rows(self.db), [("o-1", 1, "paid", 990)])

    def test_invalid_boolean_is_rejected(self):
        for invalid in (event(version=True), event(amount=False)):
            with self.subTest(invalid=invalid):
                with self.assertRaises(ValueError):
                    ingest(self.db, [invalid])
                self.assertEqual(processed_ids(self.db), [])

    def test_bad_last_row_rolls_back_early_row_and_history(self):
        with self.assertRaises(ValueError):
            ingest(self.db, [event(), event("bad", "order-2", status="unknown")])
        self.assertEqual(order_rows(self.db), [])
        self.assertEqual(processed_ids(self.db), [])

    def test_iterator_failure_rolls_back_whole_package(self):
        def delivery():
            yield event()
            raise RuntimeError("upstream read interrupted")
        with self.assertRaisesRegex(RuntimeError, "upstream read interrupted"):
            ingest(self.db, delivery())
        self.assertEqual(processed_ids(self.db), [])
        self.assertEqual(order_rows(self.db), [])

    def test_callers_transaction_can_still_be_rolled_back(self):
        self.db.execute("BEGIN")
        ingest(self.db, [event()])
        self.assertTrue(self.db.in_transaction)
        self.db.rollback()
        self.assertEqual(order_rows(self.db), [])
        self.assertEqual(processed_ids(self.db), [])

    def test_failure_keeps_callers_pending_changes(self):
        self.db.execute("BEGIN")
        self.db.execute("INSERT INTO orders VALUES ('caller',1,'pending',0)")
        with self.assertRaises(ValueError):
            ingest(self.db, [event(), event("bad", version=0)])
        self.assertTrue(self.db.in_transaction)
        self.assertEqual(order_rows(self.db), [("caller", 1, "pending", 0)])
        self.assertEqual(processed_ids(self.db), [])

    def test_starting_from_legacy_database_preserves_rows_and_id(self):
        with closing(sqlite3.connect(Path(self.temp.name) / "legacy.db")) as legacy:
            legacy.executescript("""
                CREATE TABLE orders(order_id TEXT PRIMARY KEY, version INTEGER NOT NULL,
                                    status TEXT NOT NULL, amount INTEGER NOT NULL);
                CREATE TABLE processed(event_id TEXT PRIMARY KEY);
                INSERT INTO processed VALUES('legacy-id');
                INSERT INTO orders VALUES('o-1', 3, 'paid', 990);
            """)
        with closing(open_db(Path(self.temp.name) / "legacy.db")) as reopened:
            self.assertEqual(ingest(reopened, [event("legacy-id", version=99)]), counts(duplicates=1))
            self.assertEqual(ingest(reopened, [event("e-new", version=4)]), counts(applied=1))
            self.assertEqual(order_rows(reopened), [("o-1", 4, "paid", 990)])
            self.assertEqual(processed_ids(reopened), ["e-new", "legacy-id"])

    def test_parallel_delivery_by_two_open_connections(self):
        barrier = Barrier(2, timeout=6)
        def delivery(_):
            with closing(open_db(self.path)) as db:
                barrier.wait()
                return ingest(db, [event()])
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(delivery, range(2)))
        self.assertCountEqual(results, [counts(applied=1), counts(duplicates=1)])
        self.assertEqual(order_rows(self.db), [("o-1", 1, "paid", 990)])

    def test_unrelated_metadata_does_not_make_duplicate_conflict(self):
        self.assertEqual(ingest(self.db, [event(trace="x"), event(trace="y")]),
                         counts(applied=1, duplicates=1))


if __name__ == "__main__":
    tests = list(unittest.defaultTestLoader.loadTestsFromTestCase(ImportContract))
    rows = []
    for test in tests:
        result = unittest.TestResult()
        test.run(result)
        failures = result.failures + result.errors
        rows.append(dict(test=test._testMethodName.removeprefix("test_"), passed=result.wasSuccessful(),
                         error=failures[0][1].splitlines()[-1] if failures else None))
    print(json.dumps(rows, indent=2))
