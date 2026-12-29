import json
import logging
from .connection import get_db_connection

logger = logging.getLogger("omniquery.database")

# In-memory database schema cache to avoid querying sqlite_master repeatedly
_SCHEMA_CACHE = None

def clear_schema_cache():
    """Clears the cached database schema"""
    global _SCHEMA_CACHE
    _SCHEMA_CACHE = None

def create_query_history_table():
    """Creates the query_history table automatically in company_sales.db if it doesn't exist"""
    conn = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute('''
        CREATE TABLE IF NOT EXISTS query_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
            question TEXT NOT NULL,
            sql_query TEXT,
            insights TEXT,
            rows_fetched INTEGER,
            status TEXT
        )
        ''')
        conn.commit()
    except Exception as e:
        print(f"Error creating query_history table: {e}")
    finally:
        if conn:
            conn.close()

def create_session_tables():
    """Creates the sessions and messages tables for chat history management"""
    conn = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute("PRAGMA foreign_keys = ON;")
        cursor.execute('''
        CREATE TABLE IF NOT EXISTS sessions (
            session_id TEXT PRIMARY KEY,
            session_name TEXT NOT NULL,
            owner_id TEXT DEFAULT 'default-owner',
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )
        ''')
        cursor.execute('''
        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL,
            role TEXT NOT NULL,
            content TEXT NOT NULL,
            sql_query TEXT,
            query_result_json TEXT,
            timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (session_id) REFERENCES sessions(session_id) ON DELETE CASCADE
        )
        ''')
        conn.commit()
    except Exception as e:
        print(f"Error creating session/message tables: {e}")
    finally:
        if conn:
            conn.close()

# Automatically create the required tables upon importing schema.py
create_query_history_table()
create_session_tables()

def get_db_schema() -> str:
    """Extracts schema of all tables from SQLite DB, excluding metadata/history/chat tables. Cached in memory."""
    global _SCHEMA_CACHE
    if _SCHEMA_CACHE is not None:
        return _SCHEMA_CACHE

    conn = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute("""
            SELECT sql FROM sqlite_master 
            WHERE type='table' 
            AND name NOT IN ('query_history', 'sessions', 'messages', 'sqlite_sequence');
        """)
        tables = cursor.fetchall()
        _SCHEMA_CACHE = "\n".join([t[0] for t in tables if t[0] is not None])
        return _SCHEMA_CACHE
    finally:
        if conn:
            conn.close()

def save_query_history(question: str, sql_query: str or None, insights: str or None, rows_fetched: int or None, status: str):
    """Saves a query execution log into the query_history table (legacy)"""
    conn = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute('''
        INSERT INTO query_history (question, sql_query, insights, rows_fetched, status)
        VALUES (?, ?, ?, ?, ?)
        ''', (question, sql_query, insights, rows_fetched, status))
        conn.commit()
    except Exception as e:
        print(f"Error saving query history: {e}")
        raise e
    finally:
        if conn:
            conn.close()

def get_all_history() -> list:
    """Fetches all query logs sorted by timestamp descending (legacy)"""
    conn = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT id, timestamp, question, sql_query, insights, rows_fetched, status FROM query_history ORDER BY timestamp DESC;")
        rows = cursor.fetchall()
        columns = [desc[0] for desc in cursor.description]
        return [dict(zip(columns, row)) for row in rows]
    except Exception as e:
        print(f"Error fetching query history: {e}")
        raise e
    finally:
        if conn:
            conn.close()

def delete_query_history(record_id: int):
    """Deletes a query log from query_history table"""
    conn = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute("DELETE FROM query_history WHERE id = ?;", (record_id,))
        conn.commit()
    except Exception as e:
        print(f"Error deleting query history: {e}")
        raise e
    finally:
        if conn:
            conn.close()

# New Multi-Session Chat Helpers with Owner/Tenant partition
def create_session(session_id: str, session_name: str, owner_id: str):
    """Creates a new chat session bound to a tenant/owner"""
    conn = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute('''
        INSERT INTO sessions (session_id, session_name, owner_id)
        VALUES (?, ?, ?)
        ''', (session_id, session_name, owner_id))
        conn.commit()
    except Exception as e:
        print(f"Error creating session: {e}")
        raise e
    finally:
        if conn:
            conn.close()

def get_all_sessions(owner_id: str) -> list:
    """Fetches all sessions sorted by created_at DESC, filtered by owner/tenant"""
    conn = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT session_id, session_name, created_at FROM sessions WHERE owner_id = ? ORDER BY created_at DESC;", (owner_id,))
        rows = cursor.fetchall()
        columns = [desc[0] for desc in cursor.description]
        return [dict(zip(columns, row)) for row in rows]
    except Exception as e:
        print(f"Error fetching sessions: {e}")
        raise e
    finally:
        if conn:
            conn.close()

def rename_session(session_id: str, new_name: str, owner_id: str):
    """Renames an existing session owned by owner_id"""
    conn = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute('''
        UPDATE sessions SET session_name = ? WHERE session_id = ? AND owner_id = ?
        ''', (new_name, session_id, owner_id))
        conn.commit()
    except Exception as e:
        print(f"Error renaming session: {e}")
        raise e
    finally:
        if conn:
            conn.close()

def delete_session(session_id: str, owner_id: str):
    """Deletes a session owned by owner_id and cascades to messages"""
    conn = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute("PRAGMA foreign_keys = ON;")
        cursor.execute("DELETE FROM sessions WHERE session_id = ? AND owner_id = ?;", (session_id, owner_id))
        conn.commit()
    except Exception as e:
        print(f"Error deleting session: {e}")
        raise e
    finally:
        if conn:
            conn.close()

def save_message(session_id: str, role: str, content: str, sql_query: str or None = None, query_result_json: str or None = None):
    """Saves a chat message linked to a session"""
    conn = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute('''
        INSERT INTO messages (session_id, role, content, sql_query, query_result_json)
        VALUES (?, ?, ?, ?, ?)
        ''', (session_id, role, content, sql_query, query_result_json))
        conn.commit()
    except Exception as e:
        print(f"Error saving message: {e}")
        raise e
    finally:
        if conn:
            conn.close()

def get_session_messages(session_id: str, owner_id: str, limit: int or None = None) -> list:
    """Fetches messages for a specific session sorted by timestamp ASC, verified by owner.

    When `limit` is given, only the most recent `limit` messages are fetched
    directly at the DB layer (still returned oldest-first) instead of loading
    every message in the session - callers that only need recent context
    (e.g. building chat history for the agent) should pass `limit` so the
    full table isn't scanned on every chat turn.
    """
    conn = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        # Verify ownership
        cursor.execute("SELECT 1 FROM sessions WHERE session_id = ? AND owner_id = ?;", (session_id, owner_id))
        if not cursor.fetchone():
            return []

        if limit is not None:
            cursor.execute('''
            SELECT id, session_id, role, content, sql_query, query_result_json, timestamp
            FROM messages
            WHERE session_id = ?
            ORDER BY timestamp DESC
            LIMIT ?;
            ''', (session_id, limit))
            rows = list(reversed(cursor.fetchall()))
        else:
            cursor.execute('''
            SELECT id, session_id, role, content, sql_query, query_result_json, timestamp 
            FROM messages 
            WHERE session_id = ? 
            ORDER BY timestamp ASC;
            ''', (session_id,))
            rows = cursor.fetchall()

        columns = [desc[0] for desc in cursor.description]
        return [dict(zip(columns, row)) for row in rows]
    except Exception as e:
        print(f"Error fetching session messages: {e}")
        raise e
    finally:
        if conn:
            conn.close()

def delete_customer(customer_id: int):
    """Deletes a customer and purges all traces of their name/PII from chat logs &
    history (GDPR). Returns a dict describing whether the erasure/scrub fully
    succeeded, so callers (and operators) can tell when a row was not fully
    scrubbed instead of it silently looking like a clean success."""
    conn = None
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        
        # 1. Fetch the customer name before deleting
        cursor.execute("SELECT name FROM customers WHERE customer_id = ?;", (customer_id,))
        row = cursor.fetchone()
        if not row:
            return {"status": "not_found", "customer_id": customer_id}
        customer_name = row[0]
        
        # 2. Enforce foreign keys and delete the customer (this cascades to orders)
        cursor.execute("PRAGMA foreign_keys = ON;")
        cursor.execute("DELETE FROM customers WHERE customer_id = ?;", (customer_id,))
        
        # 3. Scrub from messages table (content and query_result_json columns)
        cursor.execute("SELECT id, content, query_result_json FROM messages;")
        messages_rows = cursor.fetchall()
        unscrubbed_message_ids = []
        for m_id, content, query_result_json in messages_rows:
            updated_json = None
            updated_content = content
            
            if query_result_json:
                try:
                    data = json.loads(query_result_json)
                    modified = False
                    if "rows" in data:
                         for r_idx, r_val in enumerate(data["rows"]):
                             for c_idx, val in enumerate(r_val):
                                 if str(val) == customer_name:
                                     data["rows"][r_idx][c_idx] = "[REDACTED]"
                                     modified = True
                    if modified:
                        updated_json = json.dumps(data)
                except Exception as e:
                    # Don't silently swallow this: a row that fails to parse
                    # still may contain PII and was NOT scrubbed. Log it (by
                    # message id only, never the content) and record it so the
                    # caller can surface a partial-failure result.
                    logger.warning(
                        f"GDPR erasure for customer_id={customer_id}: failed to parse "
                        f"query_result_json for message id={m_id}; it may still contain "
                        f"unredacted PII: {e}"
                    )
                    unscrubbed_message_ids.append(m_id)
                    
            if customer_name in content:
                updated_content = content.replace(customer_name, "[REDACTED]")
                
            if updated_json is not None or updated_content != content:
                cursor.execute(
                    "UPDATE messages SET content = ?, query_result_json = ? WHERE id = ?;",
                    (updated_content, updated_json or query_result_json, m_id)
                )
                
        # 4. Scrub from query_history table
        cursor.execute("SELECT id, question, insights FROM query_history;")
        history_rows = cursor.fetchall()
        for h_id, question, insights in history_rows:
            updated_q = question
            updated_ins = insights
            modified = False
            if question and customer_name in question:
                updated_q = question.replace(customer_name, "[REDACTED]")
                modified = True
            if insights and customer_name in insights:
                updated_ins = insights.replace(customer_name, "[REDACTED]")
                modified = True
            if modified:
                cursor.execute(
                    "UPDATE query_history SET question = ?, insights = ? WHERE id = ?;",
                    (updated_q, updated_ins, h_id)
                )
                
        conn.commit()

        if unscrubbed_message_ids:
            logger.warning(
                f"GDPR erasure for customer_id={customer_id} completed with partial PII "
                f"scrub failures in message ids: {unscrubbed_message_ids}"
            )
            return {
                "status": "partial",
                "customer_id": customer_id,
                "unscrubbed_message_ids": unscrubbed_message_ids
            }
        return {"status": "success", "customer_id": customer_id}
    except Exception as e:
        print(f"Error during customer erasure: {e}")
        raise e
    finally:
        if conn:
            conn.close()
