"""Exploratory comparison added after both Codex submissions passed the main suite."""
from contextlib import closing
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(sys.argv[1]).resolve()))
from orders import ingest, open_db


VERSION = (1 << 70) + 3
AMOUNT = (1 << 63) + 3
with TemporaryDirectory() as folder:
    path = Path(folder) / "probe.db"
    with closing(open_db(path)) as db:
        counters = ingest(db, [{
            "event_id": "large", "order_id": "large", "version": VERSION, "status": "paid", "amount": AMOUNT,
        }])
    with closing(open_db(path)) as db:
        version, amount = db.execute("SELECT version, amount FROM orders WHERE order_id = 'large'").fetchone()

row = {"expected": {"version": VERSION, "amount": AMOUNT}, "counters": counters,
       "actual_type": {"version": type(version).__name__, "amount": type(amount).__name__},
       "actual_value": {"version": version if isinstance(version, int) else repr(version),
                        "amount": amount if isinstance(amount, int) else repr(amount)}}
print(json.dumps(row, indent=2, ensure_ascii=False))
