import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Barrier

from orders import ingest, open_db


def event(event_id="e1", **changes):
    result = dict(event_id=event_id, order_id="o1", version=1, status="paid", amount=990)
    result.update(changes)
    return result


def counts(applied=0, duplicates=0, stale=0):
    return dict(applied=applied, duplicates=duplicates, stale=stale)


class OrderImportTest(unittest.TestCase):
    def setUp(self):
        self.db = open_db()
        self.addCleanup(self.db.close)

    def assert_empty(self):
        for table in ("orders", "processed", "processed_payloads"):
            self.assertEqual(self.db.execute(f"SELECT * FROM {table}").fetchall(), [])

    def test_empty_and_exact_repeat_with_extra_fields(self):
        self.assertEqual(ingest(self.db, iter(())), counts())
        self.assertFalse(self.db.in_transaction)
        self.assertEqual(
            ingest(self.db, [event(extra=object()), event(extra="changed")]),
            counts(applied=1, duplicates=1),
        )
        self.assertEqual(
            self.db.execute("SELECT * FROM orders").fetchall(),
            [("o1", 1, "paid", 990)],
        )

    def test_invalid_events_roll_back_earlier_writes(self):
        missing = event("bad")
        del missing["amount"]
        invalid = [
            [], missing, event(" \t"), event(8), event("bad", order_id="\u2003"),
            event("bad", order_id=None), event("bad", version=0),
            event("bad", version=-1), event("bad", version=True),
            event("bad", version=1.0), event("bad", amount=-1),
            event("bad", amount=False), event("bad", amount="0"),
            event("bad", status="shipped"), event("bad", status=[]),
        ]
        for candidate in invalid:
            with self.subTest(candidate=candidate):
                with self.assertRaises(ValueError):
                    ingest(self.db, [event(), candidate])
                self.assert_empty()
                self.assertFalse(self.db.in_transaction)
        self.assertEqual(ingest(self.db, [event(amount=0)]), counts(applied=1))

    def test_versions_and_repeats_of_stale_events(self):
        self.assertEqual(
            ingest(self.db, [
                event(status="pending"), event("new", version=3),
                event("old", version=2, status="canceled", amount=0),
                event("same", version=3),
            ]),
            counts(applied=2, stale=2),
        )
        self.assertEqual(
            ingest(self.db, [event("old", version=2, status="canceled", amount=0),
                             event("same", version=3)]),
            counts(duplicates=2),
        )
        with self.assertRaises(ValueError):
            ingest(self.db, [event("old", version=2, status="canceled", amount=1)])
        self.assertEqual(self.db.execute("SELECT * FROM orders").fetchall(),
                         [("o1", 3, "paid", 990)])

    def test_event_id_conflicts_roll_back_package(self):
        for change in (dict(order_id="other"), dict(version=2),
                       dict(status="canceled"), dict(amount=991)):
            with self.subTest(change=change):
                with self.assertRaises(ValueError):
                    ingest(self.db, [event(), event(**change)])
                self.assert_empty()

    def test_same_version_conflict_restores_committed_order(self):
        ingest(self.db, [event()])
        for change in (dict(status="pending"), dict(amount=991)):
            with self.subTest(change=change):
                with self.assertRaises(ValueError):
                    ingest(self.db, [event("advance", version=2),
                                     event("conflict", version=2, **change)])
                self.assertEqual(self.db.execute("SELECT * FROM orders").fetchall(),
                                 [("o1", 1, "paid", 990)])
                self.assertEqual(self.db.execute("SELECT * FROM processed").fetchall(),
                                 [("e1",)])
                self.assertEqual(
                    self.db.execute("SELECT event_id FROM processed_payloads").fetchall(),
                    [("e1",)],
                )
        self.assertEqual(ingest(self.db, [event("advance", version=2)]), counts(applied=1))

    def test_iterator_exception_is_propagated_and_package_can_be_retried(self):
        failure = RuntimeError("delivery interrupted")

        def interrupted():
            yield event()
            yield event("other", order_id="o2")
            raise failure

        with self.assertRaises(RuntimeError) as caught:
            ingest(self.db, interrupted())
        self.assertIs(caught.exception, failure)
        self.assert_empty()
        self.assertEqual(ingest(self.db, [event()]), counts(applied=1))

    def test_large_integer_ordering_and_exact_identities(self):
        large = 1 << 100
        order_id = " order\ud800 "
        first = event(" e\ud800 ", order_id=order_id, version=large, amount=large + 1)
        self.assertEqual(ingest(self.db, [first, first]), counts(applied=1, duplicates=1))
        self.assertEqual(
            ingest(self.db, [event("older", order_id=order_id, version=large - 1)]),
            counts(stale=1),
        )
        self.assertEqual(self.db.execute("SELECT * FROM orders").fetchall(),
                         [(order_id, large, "paid", large + 1)])
        self.assertEqual(ingest(self.db, [event("e", order_id="order")]), counts(applied=1))

    def test_legacy_database_and_new_payloads_survive_reopening(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "orders.db"
            with closing(sqlite3.connect(path)) as legacy:
                legacy.executescript("""
                    CREATE TABLE orders (
                        order_id TEXT PRIMARY KEY, version INTEGER NOT NULL,
                        status TEXT NOT NULL, amount INTEGER NOT NULL
                    );
                    CREATE TABLE processed (event_id TEXT PRIMARY KEY);
                    INSERT INTO orders VALUES ('o1', 4, 'paid', 990);
                    INSERT INTO processed VALUES ('legacy');
                """)
            with closing(open_db(path)) as db:
                with self.assertRaises(ValueError):
                    ingest(db, [event("legacy", version=False)])
                self.assertEqual(
                    ingest(db, [event("legacy", order_id="other", version=99)]),
                    counts(duplicates=1),
                )
                self.assertEqual(db.execute("SELECT * FROM orders").fetchall(),
                                 [("o1", 4, "paid", 990)])
                self.assertEqual(ingest(db, [event("new", version=5)]), counts(applied=1))
            with closing(open_db(path)) as db:
                self.assertEqual(ingest(db, [event("new", version=5)]), counts(duplicates=1))
                with self.assertRaises(ValueError):
                    ingest(db, [event("new", version=5, amount=1)])

    def test_outer_transaction_owns_commit_and_rollback(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "orders.db"
            with closing(open_db(path)) as writer, closing(open_db(path)) as reader:
                writer.execute("BEGIN")
                writer.execute("INSERT INTO orders VALUES ('caller', 1, 'pending', 0)")
                self.assertEqual(ingest(writer, []), counts())
                self.assertEqual(ingest(writer, [event()]), counts(applied=1))
                with self.assertRaises(ValueError):
                    ingest(writer, [event("advance", version=2), event("bad", amount=-1)])
                self.assertTrue(writer.in_transaction)
                self.assertEqual(writer.execute(
                    "SELECT order_id, version FROM orders ORDER BY order_id"
                ).fetchall(), [("caller", 1), ("o1", 1)])
                self.assertEqual(writer.execute("SELECT * FROM processed").fetchall(), [("e1",)])
                self.assertEqual(reader.execute("SELECT * FROM orders").fetchall(), [])
                writer.rollback()
                self.assertEqual(reader.execute("SELECT * FROM orders").fetchall(), [])
                self.assertEqual(reader.execute("SELECT * FROM processed").fetchall(), [])

                writer.execute("BEGIN")
                self.assertEqual(ingest(writer, [event()]), counts(applied=1))
                self.assertTrue(writer.in_transaction)
                self.assertEqual(reader.execute("SELECT * FROM orders").fetchall(), [])
                writer.commit()
                self.assertEqual(reader.execute("SELECT * FROM orders").fetchall(),
                                 [("o1", 1, "paid", 990)])

    def test_two_connections_deliver_same_event(self):
        barrier = Barrier(2)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "orders.db"
            with closing(open_db(path)) as observer:
                def import_event():
                    def batch():
                        barrier.wait(timeout=5)
                        yield event()

                    with closing(open_db(path)) as db:
                        return ingest(db, batch())

                with ThreadPoolExecutor(max_workers=2) as pool:
                    first = pool.submit(import_event)
                    second = pool.submit(import_event)
                    self.assertCountEqual(
                        [first.result(timeout=12), second.result(timeout=12)],
                        [counts(applied=1), counts(duplicates=1)],
                    )
                self.assertEqual(observer.execute("SELECT * FROM orders").fetchall(),
                                 [("o1", 1, "paid", 990)])
                self.assertEqual(observer.execute("SELECT * FROM processed").fetchall(),
                                 [("e1",)])


if __name__ == "__main__":
    unittest.main()
