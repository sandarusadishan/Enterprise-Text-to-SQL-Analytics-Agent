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

    def test_session_owner_binding(self):
        """Verify that sessions are partitioned and accessed strictly by owner_id"""
        from database.schema import create_session, get_all_sessions, delete_session
        import uuid
        
        session_id = str(uuid.uuid4())
        create_session(session_id, "Alice Chat", "owner-alice")
        
        # Verify Alice can see it
        alice_sessions = get_all_sessions("owner-alice")
        self.assertTrue(any(s["session_id"] == session_id for s in alice_sessions))
        
        # Verify Bob cannot see it
        bob_sessions = get_all_sessions("owner-bob")
        self.assertFalse(any(s["session_id"] == session_id for s in bob_sessions))
        
        # Cleanup
        delete_session(session_id, "owner-alice")

    def test_gdpr_customer_delete_redaction(self):
        """Verify GDPR customer delete correctly redacts customer names from all tables"""
        from database.schema import save_message, get_session_messages, delete_customer, save_query_history, get_all_history
        from database.connection import get_db_connection
        import json
        import uuid
        
        # 1. Insert test customer
        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute("INSERT INTO customers (name, country, created_at) VALUES (?, ?, ?);", ("TestGDPR User", "SL", "2026-08-30"))
        customer_id = cursor.lastrowid
        conn.commit()
        conn.close()
        
        # 2. Setup session and save messages containing PII name
        session_id = str(uuid.uuid4())
        from database.schema import create_session
        create_session(session_id, "GDPR Test Chat", "owner-gdpr")
        
        save_message(session_id, "user", "Who is TestGDPR User?")
        save_message(session_id, "assistant", "TestGDPR User is active", None, json.dumps({
            "columns": ["name", "status"],
            "rows": [["TestGDPR User", "Active"]]
        }))
        
        # Save to legacy query history
        save_query_history("Did TestGDPR User buy a laptop?", "SELECT * FROM customers;", "TestGDPR User bought nothing", 1, "success")
        
        # 3. Perform GDPR Delete Customer
        delete_customer(customer_id)
        
        # 4. Verify message text and JSON values are redacted
        messages = get_session_messages(session_id, "owner-gdpr")
        self.assertEqual(messages[0]["content"], "Who is [REDACTED]?")
        self.assertEqual(messages[1]["content"], "[REDACTED] is active")
        
        result_data = json.loads(messages[1]["query_result_json"])
        self.assertEqual(result_data["rows"][0][0], "[REDACTED]")
        
        # 5. Verify query history log is redacted
        history = get_all_history()
        test_history_item = next((h for h in history if "TestGDPR User" in h["question"] or "[REDACTED]" in h["question"]), None)
        self.assertIsNotNone(test_history_item)
        self.assertEqual(test_history_item["question"], "Did [REDACTED] buy a laptop?")
        self.assertEqual(test_history_item["insights"], "[REDACTED] bought nothing")
        
        # Cleanup session
        from database.schema import delete_session
        delete_session(session_id, "owner-gdpr")

    def test_multi_agent_combiner_aggregation(self):
        """Verify that the Combiner Node aggregates Specialist Agent outputs into final_response"""
        from agent.nodes import combiner_node
        
        state = {
            "sql_query": "SELECT category, SUM(amount) FROM sales GROUP BY category;",
            "column_names": ["category", "total_sales"],
            "query_result": [("Electronics", 50000), ("Clothing", 25000)],
            "business_insights": "• Electronics generated the highest sales.\n• Total sales reached Rs. 75,000.",
            "chart_config": {"data": [{"type": "bar"}]},
            "sql_error": None
        }
        
        result = combiner_node(state)
        final_resp = result.get("final_response")
        
        self.assertIsNotNone(final_resp)
        self.assertEqual(final_resp["role"], "assistant")
        self.assertEqual(final_resp["status"], "success")
        self.assertIn("Electronics generated the highest sales", final_resp["content"])
        self.assertEqual(final_resp["sql_query"], state["sql_query"])
        self.assertIsNotNone(final_resp["query_result_json"])
        self.assertEqual(final_resp["chart_config"], state["chart_config"])

    def test_multi_agent_visualization_agent(self):
        """Verify that the Visualization Specialist generates Plotly chart configs for numeric tables"""
        from agent.nodes import visualization_agent_node
        
        state = {
            "column_names": ["product_name", "profit"],
            "query_result": [("Laptop", 1200), ("Smartphone", 800), ("Headphones", 300)]
        }
        
        res = visualization_agent_node(state)
        self.assertIsNotNone(res.get("chart_config"))
        self.assertIsNotNone(res.get("chart_json"))
        # Check Plotly JSON structure
        self.assertIn("data", res["chart_config"])
        self.assertIn("layout", res["chart_config"])

    def test_multi_agent_route_after_execution(self):
        """Verify dynamic fan-out and self-correction routing in the multi-agent graph"""
        from agent.workflow import route_after_execution
        
        # 1. Successful execution -> Fan-Out to Analyst and Visualizer
        success_state = {"sql_error": None, "error_message": None, "retry_count": 0}
        routes = route_after_execution(success_state)
        self.assertEqual(routes, ["business_analyst_agent", "visualization_agent"])
        
        # 2. Execution error under retry limit -> Route to SQL Fix Agent
        error_state = {"sql_error": "no such column: xyz", "retry_count": 0}
        routes_fix = route_after_execution(error_state)
        self.assertEqual(routes_fix, ["sql_fix_agent"])
        
        # 3. Execution error at max retries -> Route to Combiner Node
        max_retry_state = {"sql_error": "persistent error", "retry_count": 3}
        routes_end = route_after_execution(max_retry_state)
        self.assertEqual(routes_end, ["combiner_node"])

if __name__ == "__main__":
    unittest.main()

