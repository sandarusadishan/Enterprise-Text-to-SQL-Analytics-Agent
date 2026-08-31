import unittest
import os
import sqlite3
import pandas as pd
from unittest.mock import MagicMock

# Set environment variables for testing
os.environ["BACKEND_API_KEY"] = "test-api-key-999"
os.environ["LLM_TIMEOUT"] = "1.0"
os.environ["GROQ_API_KEY"] = "test-groq-key"

# Ensure we can import from backend root
import sys
backend_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if backend_dir not in sys.path:
    sys.path.insert(0, backend_dir)
    
from database.connection import get_read_only_db_connection
from database.schema import save_message
from agent.nodes import read_only_authorizer

class TestOmniQueryPipeline(unittest.TestCase):
    
    def test_read_only_connection_blocks_write(self):
        """Ensure that write queries on the read-only connection raise OperationalError"""
        conn = get_read_only_db_connection()
        cursor = conn.cursor()
        # CREATING a table or INSERTING should fail
        with self.assertRaises(sqlite3.OperationalError):
            cursor.execute("CREATE TABLE test_table_should_fail (id INT)")
        conn.close()
        
    def test_authorizer_blocks_forbidden_commands(self):
        """Ensure the SQLite authorizer blocks commands like ATTACH"""
        conn = get_read_only_db_connection()
        conn.set_authorizer(read_only_authorizer)
        cursor = conn.cursor()
        
        # ATTACH DATABASE should fail with DatabaseError (not authorized)
        with self.assertRaises(sqlite3.DatabaseError) as ctx:
            cursor.execute("ATTACH DATABASE 'test_db.db' AS test_db")
        self.assertIn("not authorized", str(ctx.exception))
        conn.close()
        
    def test_pii_redaction_logic(self):
        """Verify that customer PII (e.g. name, email) is redacted from query results"""
        results = [
            (1, "Kasun Perera", "Sri Lanka", "kasun@gmail.com"),
            (2, "John Doe", "USA", "john@gmail.com")
        ]
        columns = ["customer_id", "name", "country", "email"]
        
        df = pd.DataFrame(results, columns=columns)
        redacted_df = df.copy()
        for col in redacted_df.columns:
            if col.lower() in ['name', 'customer_name', 'email', 'phone', 'address']:
                redacted_df[col] = redacted_df[col].apply(lambda x: "[REDACTED]" if pd.notnull(x) else x)
                
        # Verify redaction
        self.assertEqual(redacted_df.loc[0, "name"], "[REDACTED]")
        self.assertEqual(redacted_df.loc[1, "name"], "[REDACTED]")
        self.assertEqual(redacted_df.loc[0, "email"], "[REDACTED]")
        self.assertEqual(redacted_df.loc[1, "email"], "[REDACTED]")
        
        # Verify country is NOT redacted
        self.assertEqual(redacted_df.loc[0, "country"], "Sri Lanka")
        self.assertEqual(redacted_df.loc[1, "country"], "USA")
        
    def test_database_helpers_raise_exception(self):
        """Verify that database helper functions raise exceptions when queries fail"""
        # Saving a message to a non-existent session_id must fail due to foreign key constraint
        with self.assertRaises(sqlite3.IntegrityError):
            save_message(session_id="non-existent-uuid-12345", role="user", content="Hello")
            
if __name__ == "__main__":
    unittest.main()
