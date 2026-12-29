import re
import sys
import os
import json
import logging
import sqlite3
import time
import pandas as pd
import plotly.express as px

# Force standard output to UTF-8 to prevent charmap UnicodeEncodeError on Windows
if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8')
if hasattr(sys.stderr, 'reconfigure'):
    sys.stderr.reconfigure(encoding='utf-8')

from dotenv import load_dotenv
from langchain_groq import ChatGroq
from langchain_core.messages import SystemMessage, HumanMessage
from database.connection import get_db_connection, get_read_only_db_connection
from database.schema import get_db_schema
from .state import AgentState
from .prompts import (
    SQL_SPECIALIST_PROMPT,
    SQL_FIX_PROMPT,
    BUSINESS_ANALYST_PROMPT,
    SQL_GENERATION_PROMPT,
    ANALYTICS_PROMPT,
    USER_QUESTION_TEMPLATE
)

# Configure logging
logger = logging.getLogger("omniquery.agent")

# PII Log Scrubbing helper
def scrub_log_text(text: str) -> str:
    if not text:
        return text
    # Scrub email addresses
    text = re.sub(r'[\w\.-]+@[\w\.-]+\.\w+', '[EMAIL_REDACTED]', text)
    # Scrub phone numbers
    text = re.sub(r'\+?\d{9,15}|\d{3}-\d{3}-\d{4}', '[PHONE_REDACTED]', text)
    # Scrub SQL string literals
    text = re.sub(r"'(.*?)'", "'[REDACTED]'", text)
    text = re.sub(r'"(.*?)"', '"[REDACTED]"', text)
    return text

def log_info(msg: str):
    logger.info(scrub_log_text(msg))

def log_error(msg: str):
    logger.error(scrub_log_text(msg))

def log_warning(msg: str):
    logger.warning(scrub_log_text(msg))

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

# Columns that may carry customer PII. Used both to redact raw query results
# (by real source column, not by whatever alias the model chose - see
# get_sensitive_column_indices below) and to tokenize PII out of text sent to
# the LLM.
SENSITIVE_COLUMNS = {'name', 'customer_name', 'email', 'phone', 'address'}

# In-memory cache of the customers table's PII values (name/country) used for
# PII tokenization, with a short TTL. tokenize_pii() is invoked up to a few
# times per chat turn (SQL specialist, SQL fix, business analyst); without
# this cache each call re-scans the entire customers table, which gets more
# expensive as the table grows. A short TTL keeps the cache fresh without
# re-querying on every single call.
_PII_CACHE_TTL_SECONDS = 30
_pii_value_cache = {"names": [], "countries": [], "fetched_at": 0.0}

def _get_customer_pii_values() -> tuple[list, list]:
    """Returns (names, countries) for PII tokenization, served from a short-lived
    in-memory cache instead of re-querying the full customers table on every call."""
    now = time.time()
    if (now - _pii_value_cache["fetched_at"]) < _PII_CACHE_TTL_SECONDS and _pii_value_cache["fetched_at"] > 0:
        return _pii_value_cache["names"], _pii_value_cache["countries"]

    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT name, country FROM customers;")
        rows = cursor.fetchall()
        conn.close()

        # Sort values by length descending to replace longer names first
        names = sorted(list(set([r[0] for r in rows if r[0]])), key=len, reverse=True)
        countries = sorted(list(set([r[1] for r in rows if r[1]])), key=len, reverse=True)

        _pii_value_cache["names"] = names
        _pii_value_cache["countries"] = countries
        _pii_value_cache["fetched_at"] = now
        return names, countries
    except Exception as e:
        logger.warning(f"DB error during PII tokenization: {e}")
        # Fall back to whatever we last had cached (possibly empty) rather than failing the request
        return _pii_value_cache["names"], _pii_value_cache["countries"]

# PII Tokenization helper (so PII is never sent to the LLM)
def tokenize_pii(text: str) -> tuple[str, dict]:
    if not text:
        return text, {}

    replacements = {}
    tokenized_text = text
    token_counter = 0

    names, countries = _get_customer_pii_values()

    for val in names + countries:
        if val in tokenized_text:
            token = f"TOKEN_PII_{token_counter}"
            replacements[token] = val
            tokenized_text = tokenized_text.replace(val, token)
            token_counter += 1

    # Regex email matcher
    emails = re.findall(r'[\w\.-]+@[\w\.-]+\.\w+', tokenized_text)
    for email in emails:
        token = f"TOKEN_PII_{token_counter}"
        replacements[token] = email
        tokenized_text = tokenized_text.replace(email, token)
        token_counter += 1

    return tokenized_text, replacements

def restore_pii(sql: str, replacements: dict) -> str:
    if not sql or not replacements:
        return sql
    restored_sql = sql
    for token, original in replacements.items():
        restored_sql = restored_sql.replace(token, original)
    return restored_sql

# ==========================================
# Helpers: resolve output columns back to their real source column
# ==========================================
def _split_top_level_commas(expr: str) -> list:
    """Splits a SQL expression list (e.g. a SELECT clause) on commas that are
    not nested inside parentheses or string literals, so function calls like
    COUNT(a, b) aren't split in the middle."""
    parts = []
    depth = 0
    current = []
    quote = None
    for ch in expr:
        if quote:
            current.append(ch)
            if ch == quote:
                quote = None
            continue
        if ch in ("'", '"'):
            quote = ch
            current.append(ch)
            continue
        if ch == '(':
            depth += 1
        elif ch == ')':
            depth -= 1
        if ch == ',' and depth == 0:
            parts.append(''.join(current))
            current = []
        else:
            current.append(ch)
    parts.append(''.join(current))
    return parts

def get_sensitive_column_indices(sql: str) -> set:
    """Identifies which positional output columns of a SELECT statement reference
    a PII source column (e.g. customers.name), by inspecting the real column
    reference in the SQL text rather than the output label the model chose.

    This closes the bypass where the model writes e.g. `SELECT name AS x FROM
    customers`: the result column is labelled `x`, but this still flags index 0
    as sensitive because the underlying expression references `name`.
    """
    if not sql:
        return set()

    select_match = re.search(r'\bSELECT\b', sql, re.IGNORECASE)
    if not select_match:
        return set()
    after_select = sql[select_match.end():]

    from_match = re.search(r'\bFROM\b', after_select, re.IGNORECASE)
    select_clause = after_select[:from_match.start()] if from_match else after_select

    # Strip a leading DISTINCT/ALL modifier so it doesn't get treated as part of
    # the first column expression.
    select_clause = re.sub(r'^\s*(DISTINCT|ALL)\s+', '', select_clause, flags=re.IGNORECASE)

    sensitive_idx = set()
    for idx, expr in enumerate(_split_top_level_commas(select_clause)):
        for col in SENSITIVE_COLUMNS:
            if re.search(r'\b' + re.escape(col) + r'\b', expr, re.IGNORECASE):
                sensitive_idx.add(idx)
                break
    return sensitive_idx

# ==========================================
# 1. Specialist Agent 1: SQL Specialist Agent
# ==========================================
def sql_specialist_agent_node(state: AgentState) -> AgentState:
    """Specialist Agent: Crafts highly optimized, schema-valid SQLite queries."""
    log_info(f"[Agent 1: SQL Specialist] Question: '{state['question']}'")
    schema = get_db_schema()

    # Tokenize user question to strip PII
    tokenized_question, replacements = tokenize_pii(state['question'])

    # Prepend history context if present, tokenizing history as well
    history_str = state.get("history", "")
    tokenized_history = history_str
    if history_str:
        for token, original in replacements.items():
            tokenized_history = tokenized_history.replace(original, token)

    question_with_context = tokenized_question
    if tokenized_history:
        question_with_context = f"Conversation History:\n{tokenized_history}\n\nUser's Current Question: {tokenized_question}"

    # Send the fixed operating instructions as a SYSTEM message and the
    # untrusted user question as a separately fenced USER message, so the
    # question can never be mistaken for (or override) the instructions.
    system_prompt = SQL_SPECIALIST_PROMPT.format(schema=schema)
    user_prompt = USER_QUESTION_TEMPLATE.format(question=question_with_context)
    response = llm.invoke([
        SystemMessage(content=system_prompt),
        HumanMessage(content=user_prompt)
    ])
    raw_sql = get_content_text(response.content).strip()

    # Strip markdown block decorations if generated
    cleaned_sql = re.sub(r'```sql|```', '', raw_sql).strip()

    log_info(f"[Agent 1: SQL Specialist] Generated SQL: {cleaned_sql}")
    return {
        "sql_query": cleaned_sql,
        "sql_error": None,
        "error_message": None,
        "pii_replacements": replacements
    }

# ==========================================
# 2. Tool Node: Database Execution Engine
# ==========================================
def execute_sql_node(state: AgentState) -> AgentState:
    """Executes validated SQL against read-only SQLite with LumioGuard authorizers."""
    log_info("[Tool: DB Execution Engine] Running Query...")
    sql = state.get("sql_query")

    if not sql:
        return {
            "sql_error": "No SQL query provided to execute.",
            "error_message": "No SQL query provided to execute.",
            "query_result": None,
            "column_names": None
        }

    # Security Guardrail Check (Strictly Read-Only on SQLite / MS SQL)
    forbidden_keywords = ["DROP", "DELETE", "UPDATE", "INSERT", "ALTER", "TRUNCATE", "CREATE"]
    if any(keyword in sql.upper() for keyword in forbidden_keywords):
        err_msg = "SECURITY ERROR: Only READ-ONLY (SELECT) queries are allowed!"
        return {
            "sql_error": err_msg,
            "error_message": err_msg,
            "query_result": None,
            "column_names": None
        }

    try:
        # Restore tokenized parameters back to real values prior to DB execution
        replacements = state.get("pii_replacements") or {}
        real_sql = restore_pii(sql, replacements)

        # Resolve, by real source column rather than whatever output alias the
        # model chose, which positional result columns touch PII source columns
        # (e.g. `SELECT name AS x FROM customers` still flags index 0).
        sensitive_indices = get_sensitive_column_indices(real_sql)

        # Establish a strict read-only database connection
        conn = get_read_only_db_connection()
        conn.set_authorizer(read_only_authorizer)
        cursor = conn.cursor()
        cursor.execute(real_sql)

        # Get columns list from cursor description
        columns = [description[0] for description in cursor.description] if cursor.description else []

        # Cap row materialization at 100 rows to prevent memory exhaustion
        results = cursor.fetchmany(100)

        # Convert to list of tuples and redact PII columns from raw query results.
        # A column is redacted if either its output label OR its real underlying
        # source column (resolved above, independent of any AS alias) is a known
        # PII column.
        results_tuples = []
        for row in results:
            row_list = list(row)
            for idx, col in enumerate(columns):
                if col.lower() in SENSITIVE_COLUMNS or idx in sensitive_indices:
                    if row_list[idx] is not None:
                         row_list[idx] = "[REDACTED]"
            results_tuples.append(tuple(row_list))

        conn.close()

        log_info(f"[Tool: DB Execution Engine] Executed Successfully! Rows fetched: {len(results_tuples)}")
        return {
            "query_result": results_tuples,
            "column_names": columns,
            "sql_error": None,
            "error_message": None
        }
    except Exception as e:
        scrubbed_err = scrub_log_text(str(e))
        log_error(f"[Tool: DB Execution Engine] SQL Execution Failed: {scrubbed_err}")
        return {
            "sql_error": scrubbed_err,
            "error_message": scrubbed_err,
            "retry_count": state.get("retry_count", 0) + 1
        }

# ==========================================
# 3. Specialist Sub-Node: Self-Correction Specialist
# ==========================================
def sql_fix_node(state: AgentState) -> AgentState:
    """Specialist Node: Diagnoses runtime SQLite errors and repairs the query."""
    err = state.get("sql_error") or state.get("error_message")
    log_warning(f"[Agent 1: SQL Self-Healing] Repairing SQL Error: {err}")
    schema = get_db_schema()

    replacements = state.get("pii_replacements") or {}
    tokenized_question, _ = tokenize_pii(state['question'])

    history_str = state.get("history", "")
    tokenized_history = history_str
    if history_str:
        for token, original in replacements.items():
            tokenized_history = tokenized_history.replace(original, token)

    question_with_context = tokenized_question
    if tokenized_history:
        question_with_context = f"Conversation History:\n{tokenized_history}\n\nUser's Current Question: {tokenized_question}"

    # Same role separation as sql_specialist_agent_node: fixed instructions as
    # SYSTEM, untrusted question as a separately fenced USER message.
    system_prompt = SQL_FIX_PROMPT.format(
        schema=schema,
        sql_query=state.get('sql_query', ''),
        error_message=err
    )
    user_prompt = USER_QUESTION_TEMPLATE.format(question=question_with_context)
    response = llm.invoke([
        SystemMessage(content=system_prompt),
        HumanMessage(content=user_prompt)
    ])
    fixed_sql = re.sub(r'```sql|```', '', get_content_text(response.content).strip()).strip()
    log_info(f"[Agent 1: SQL Self-Healing] Corrected SQL: {fixed_sql}")

    return {
        "sql_query": fixed_sql,
        "sql_error": None,
        "error_message": None
    }

# ==========================================
# 4. Specialist Agent 2: Business Analyst Agent (Parallel Fan-Out)
# ==========================================
def business_analyst_agent_node(state: AgentState) -> AgentState:
    """Specialist Agent: Analyzes numerical outputs and generates executive business insights."""
    log_info("[Agent 2: Business Analyst] Analyzing data and deriving business insights...")
    results = state.get("query_result")
    columns = state.get("column_names")

    if not results or not columns:
        no_data_msg = "No data found for the given query."
        return {
            "business_insights": no_data_msg,
            "insights": no_data_msg
        }

    # Build DataFrame from db rows (already redacted by execute_sql_node)
    df = pd.DataFrame(results, columns=columns)

    replacements = state.get("pii_replacements") or {}
    tokenized_question, _ = tokenize_pii(state['question'])

    # Prompt LLM for executive insights
    prompt = BUSINESS_ANALYST_PROMPT.format(question=tokenized_question, data_df=df.to_string(index=False))
    insights_response = get_content_text(llm.invoke(prompt).content).strip()

    # Restore PII tokens back to original values in the final insights response
    real_insights = restore_pii(insights_response, replacements)
    log_info("[Agent 2: Business Analyst] Insights generated successfully.")

    return {
        "business_insights": real_insights,
        "insights": real_insights
    }

# ==========================================
# 5. Specialist Agent 3: Visualization Specialist Agent (Parallel Fan-Out)
# ==========================================
def visualization_agent_node(state: AgentState) -> AgentState:
    """Specialist Agent: Evaluates result structure and generates interactive Chart configurations."""
    log_info("[Agent 3: Visualization Specialist] Generating chart configurations...")
    results = state.get("query_result")
    columns = state.get("column_names")

    if not results or not columns or len(results) == 0:
        return {
            "chart_config": None,
            "chart_json": None
        }

    df = pd.DataFrame(results, columns=columns)
    fig = None
    chart_dict = None

    try:
        # Determine visualizability
        if len(df.columns) >= 2 and len(df) > 0:
            x_col = df.columns[1] if len(df.columns) > 1 else df.columns[0]
            y_col = df.columns[-1]

            if pd.api.types.is_numeric_dtype(df[y_col]):
                fig = px.bar(df, x=x_col, y=y_col, title=f"{y_col} by {x_col}", template="plotly_white")
                chart_dict = fig.to_plotly_json()
    except Exception as e:
        log_warning(f"[Agent 3: Visualization Specialist] Chart generation note: {e}")
        fig = None
        chart_dict = None

    log_info("[Agent 3: Visualization Specialist] Visualizations generated.")
    return {
        "chart_config": chart_dict,
        "chart_json": fig
    }

# ==========================================
# 6. Combiner / Aggregator Node (Fan-In)
# ==========================================
def combiner_node(state: AgentState) -> AgentState:
    """Consolidates specialist agent outputs into the unified contract expected by API & UI."""
    log_info("[Combiner Node: Fan-In] Aggregating Multi-Agent responses...")

    err_msg = state.get("sql_error") or state.get("error_message")
    sql = state.get("sql_query")
    columns = state.get("column_names") or []
    rows = state.get("query_result") or []
    insights = state.get("business_insights") or state.get("insights")
    chart_config = state.get("chart_config")

    if err_msg:
        assistant_content = f"❌ Execution Error: {err_msg}"
        result_json_str = None
        status = "error"
    else:
        assistant_content = insights if insights else "Here are the query results:"
        result_json_str = json.dumps({"columns": columns, "rows": rows}) if columns else None
        status = "success"

    final_payload = {
        "role": "assistant",
        "content": assistant_content,
        "sql_query": sql,
        "query_result_json": result_json_str,
        "chart_config": chart_config,
        "insights": assistant_content,
        "status": status,
        "error_message": err_msg
    }

    log_info("[Combiner Node: Fan-In] Multi-Agent aggregation completed.")
    return {
        "final_response": final_payload,
        "insights": assistant_content,
        "error_message": err_msg
    }

# Backward compatibility aliases
generate_sql_node = sql_specialist_agent_node
fix_sql_node = sql_fix_node
generate_analytics_node = business_analyst_agent_node
