import sqlite3

DB_PATH = "company_sales.db"

def get_db_connection():
    """Establishes and returns a connection to the local SQLite database"""
    conn = sqlite3.connect(DB_PATH, timeout=30.0)
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn

def get_read_only_db_connection():
    """Establishes and returns a read-only connection to the local SQLite database"""
    conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True, timeout=30.0)
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn

