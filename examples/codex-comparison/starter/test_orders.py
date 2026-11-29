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
