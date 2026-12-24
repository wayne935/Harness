"""Tables and opening a database file."""

import sqlite3

SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE users (name TEXT PRIMARY KEY, role TEXT NOT NULL);
CREATE TABLE products (
    sku TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    price INTEGER NOT NULL,              -- cents
    on_hand INTEGER NOT NULL DEFAULT 0,  -- always the sum of this product's movements
    reserved INTEGER NOT NULL DEFAULT 0  -- always the sum of its open order lines
);
CREATE TABLE movements (
    seq INTEGER PRIMARY KEY,
    at TEXT NOT NULL,
    sku TEXT NOT NULL REFERENCES products(sku),
    kind TEXT NOT NULL,
    qty INTEGER NOT NULL,
    ref TEXT NOT NULL
);
CREATE TABLE orders (
    pos INTEGER PRIMARY KEY,             -- order of creation
    id TEXT NOT NULL UNIQUE,
    customer TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE order_lines (
    order_id TEXT NOT NULL REFERENCES orders(id),
    pos INTEGER NOT NULL,
    sku TEXT NOT NULL REFERENCES products(sku),
    qty INTEGER NOT NULL,
    price INTEGER NOT NULL,              -- cents, as it was when the order was created
    PRIMARY KEY (order_id, pos)
);
CREATE TABLE audit (
    seq INTEGER PRIMARY KEY,
    at TEXT NOT NULL,
    by TEXT NOT NULL,
    op TEXT NOT NULL,
    ref TEXT NOT NULL
);
CREATE TABLE keys (key TEXT PRIMARY KEY, request TEXT NOT NULL, result TEXT NOT NULL);
INSERT INTO users VALUES ('admin', 'manager');
"""


def connect(path: str) -> sqlite3.Connection:
    con = sqlite3.connect(path, isolation_level=None)  # transactions are explicit, see engine.py
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    if not con.execute("SELECT 1 FROM sqlite_master WHERE name = 'meta'").fetchone():
        con.executescript("BEGIN;" + SCHEMA + f"INSERT INTO meta VALUES ('schema_version', '{SCHEMA_VERSION}'); COMMIT;")
    return con
