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
