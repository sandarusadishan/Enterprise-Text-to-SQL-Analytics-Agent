import re
import sys
import os
import logging
import sqlite3
import pandas as pd
import plotly.express as px

# Force standard output to UTF-8 to prevent charmap UnicodeEncodeError on Windows
if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8')
if hasattr(sys.stderr, 'reconfigure'):
    sys.stderr.reconfigure(encoding='utf-8')

from dotenv import load_dotenv
from langchain_groq import ChatGroq
from database.connection import get_db_connection, get_read_only_db_connection
from database.schema import get_db_schema
from .state import AgentState
from .prompts import SQL_GENERATION_PROMPT, SQL_FIX_PROMPT, ANALYTICS_PROMPT

# Configure logging
logger = logging.getLogger("omniquery.agent")

# Load environment variables
load_dotenv()

# Initialize the Groq model for Agent actions with timeouts and retries
llm_raw = ChatGroq(
    model="groq/compound",
    temperature=0,
    timeout=float(os.getenv("LLM_TIMEOUT", "30.0"))
)
llm = llm_raw.with_retry(stop_after_attempt=3)

def get_content_text(content) -> str:
    """Helper to extract text from Langchain AI Message content (handles list of dicts)"""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, dict):
                if part.get("type") == "text":
                    parts.append(part.get("text", ""))
            else:
                parts.append(str(part))
        return "".join(parts)
    return str(content)

def redact_sql_literals(sql: str) -> str:
    """Redacts quoted literal values (e.g. WHERE/LIKE clause values) from a SQL
    string before it is logged, since LLM-generated SQL can embed literal PII
    pulled straight from the user's question."""
    if not sql:
        return sql
    return re.sub(r"'[^']*'", "'<redacted>'", sql)

# Hard cap on rows returned to the caller, independent of what the
# LLM-generated SQL requests
MAX_ROWS_RETURNED = 1000

# SQLite custom authorizer callback to block write operations
def read_only_authorizer(action, arg1, arg2, dbname, trigger):
    allowed_actions = {
        sqlite3.SQLITE_SELECT,
        sqlite3.SQLITE_READ,
        sqlite3.SQLITE_FUNCTION
    }
    if action in allowed_actions:
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY

# 1. SQL Generation Node
def generate_sql_node(state: AgentState) -> AgentState:
    logger.info(f"[Node 1: Generate SQL] Received question (length={len(state['question'])})")
    schema = get_db_schema()

    # Prepend history context if present
    history_str = state.get("history", "")
    question_with_context = state['question']
    if history_str:
        question_with_context = f"Conversation History:\n{history_str}\n\nUser's Current Question: {state['question']}"

    prompt = SQL_GENERATION_PROMPT.format(schema=schema, question=question_with_context)
    response = llm.invoke(prompt)
    raw_sql = get_content_text(response.content).strip()

    # Strip markdown block decorations if generated
    cleaned_sql = re.sub(r'```sql|```', '', raw_sql).strip()

    logger.info(f"Generated SQL: {redact_sql_literals(cleaned_sql)}")
    return {
        "sql_query": cleaned_sql,
        "error_message": None
    }

# 2. Database Execution Node
def execute_sql_node(state: AgentState) -> AgentState:
    logger.info("[Node 2: Execute SQL] Running Query...")
    sql = state.get("sql_query")

    # Security Guardrail Check (Strictly Read-Only on MS SQL / SQLite)
    forbidden_keywords = ["DROP", "DELETE", "UPDATE", "INSERT", "ALTER", "TRUNCATE", "CREATE"]
    if any(keyword in sql.upper() for keyword in forbidden_keywords):
        return {
            "error_message": "SECURITY ERROR: Only READ-ONLY (SELECT) queries are allowed!",
            "query_result": None,
            "column_names": None
        }

    try:
        # Establish a strict read-only database connection
        conn = get_read_only_db_connection()
        conn.set_authorizer(read_only_authorizer)
        cursor = conn.cursor()
        cursor.execute(sql)

        # Get columns list from cursor description
        columns = [description[0] for description in cursor.description] if cursor.description else []

        # Enforce a hard row cap server-side, independent of what the LLM-generated
        # query requests, so a broad SELECT can never fully materialize in memory
        results = cursor.fetchmany(MAX_ROWS_RETURNED)
        truncated = cursor.fetchone() is not None

        # Parse row objects to clean tuples
        results_tuples = [tuple(row) for row in results]
        conn.close()

        if truncated:
            logger.warning(f"Query result truncated to the first {MAX_ROWS_RETURNED} rows.")
        logger.info(f"Executed Successfully! Rows fetched: {len(results_tuples)}")
        return {
            "query_result": results_tuples,
            "column_names": columns,
            "error_message": None,
            "truncated": truncated
        }
    except Exception as e:
        logger.error(f"SQL Execution Failed: {e}")
        return {
            "error_message": str(e),
            "retry_count": state.get("retry_count", 0) + 1
        }

# 3. Self-Correction Node
def fix_sql_node(state: AgentState) -> AgentState:
    logger.warning(f"[Node 3: Self-Correction] Fixing SQL Error: {state['error_message']}")
    schema = get_db_schema()

    history_str = state.get("history", "")
    question_with_context = state['question']
    if history_str:
        question_with_context = f"Conversation History:\n{history_str}\n\nUser's Current Question: {state['question']}"

    prompt = SQL_FIX_PROMPT.format(
        schema=schema,
        sql_query=state['sql_query'],
        error_message=state['error_message'],
        question=question_with_context
    )
    response = llm.invoke(prompt)
    fixed_sql = re.sub(r'```sql|```', '', get_content_text(response.content).strip()).strip()
    logger.info(f"Corrected SQL: {redact_sql_literals(fixed_sql)}")

    return {
        "sql_query": fixed_sql,
        "error_message": None
    }

# 4. Analytics & Visualization Node
def generate_analytics_node(state: AgentState) -> AgentState:
    logger.info("[Node 4: Analytics & Insights] Generating Insights & Chart...")
    results = state.get("query_result")
    columns = state.get("column_names")

    if not results or not columns:
        return {"insights": "No data found to generate analytics.", "chart_json": None}

    # Build DataFrame from db rows
    df = pd.DataFrame(results, columns=columns)

    # Redact customer personal data (PII) before sending to external LLM
    redacted_df = df.copy()
    for col in redacted_df.columns:
        if col.lower() in ['name', 'customer_name', 'email', 'phone', 'address']:
            redacted_df[col] = redacted_df[col].apply(lambda x: "[REDACTED]" if pd.notnull(x) else x)

    # Prompt Gemini for text summary insights
    prompt = ANALYTICS_PROMPT.format(question=state['question'], data_df=redacted_df.to_string(index=False))
    insights_response = get_content_text(llm.invoke(prompt).content).strip()

    # Generate Interactive Plotly Fig Config if valid columns are present
    fig = None
    if len(df.columns) >= 2 and len(df) > 0:
        x_col = df.columns[1] if len(df.columns) > 1 else df.columns[0]
        y_col = df.columns[-1]

        if pd.api.types.is_numeric_dtype(df[y_col]):
            fig = px.bar(df, x=x_col, y=y_col, title=f"{y_col} by {x_col}", template="plotly_white")

    if state.get("truncated"):
        insights_response = (
            f"⚠️ Results were truncated to the first {MAX_ROWS_RETURNED} rows.\n\n"
            + insights_response
        )

    logger.info("Analytics & Visualizations Ready!")
    return {
        "insights": insights_response,
        "chart_json": fig
    }
