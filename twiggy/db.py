import os, sqlite3, threading

SCHEMA = """
PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS users(
  id TEXT PRIMARY KEY, email TEXT UNIQUE, password TEXT,
  diet TEXT NOT NULL, allergens TEXT NOT NULL, budget INTEGER NOT NULL,
  city TEXT NOT NULL, address TEXT NOT NULL, lat REAL NOT NULL, lng REAL NOT NULL,
  limits TEXT NOT NULL DEFAULT '{}');
CREATE TABLE IF NOT EXISTS tokens(
  hash TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id), expires_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS cart_items(
  user_id TEXT NOT NULL REFERENCES users(id), dish_id TEXT NOT NULL,
  qty INTEGER NOT NULL CHECK(qty BETWEEN 1 AND 50), PRIMARY KEY(user_id, dish_id));
CREATE TABLE IF NOT EXISTS confirmations(
  id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id), fingerprint TEXT NOT NULL,
  expires_at REAL NOT NULL, high_value_acked INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS orders(
  id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id), restaurant_id TEXT NOT NULL,
  lines TEXT NOT NULL, total INTEGER NOT NULL, address TEXT NOT NULL, eta_minutes INTEGER NOT NULL,
  placed_at REAL NOT NULL, cancelled INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS chats(
  user_id TEXT PRIMARY KEY REFERENCES users(id), state TEXT NOT NULL);
"""

class DB:
    """One SQLite connection behind a lock. Enough for a single-process demo."""
    def __init__(self, path: str | None = None):
        self.lock = threading.RLock()
        self.conn = sqlite3.connect(path or os.getenv("DB_PATH", "twiggy.db"),
                                    check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)

    def run(self, sql, *args):
        with self.lock:
            return self.conn.execute(sql, args)

    def one(self, sql, *args):
        with self.lock:
            return self.conn.execute(sql, args).fetchone()

    def all(self, sql, *args):
        with self.lock:
            return self.conn.execute(sql, args).fetchall()
