import re
import sys
import os
import json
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
from .prompts import (
    SQL_SPECIALIST_PROMPT,
    SQL_FIX_PROMPT,
    BUSINESS_ANALYST_PROMPT,
    SQL_GENERATION_PROMPT,
    ANALYTICS_PROMPT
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

# PII Tokenization helper (so PII is never sent to the LLM)
def tokenize_pii(text: str) -> tuple[str, dict]:
    if not text:
        return text, {}
        
    replacements = {}
    tokenized_text = text
    token_counter = 0
    
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT name, country FROM customers;")
        rows = cursor.fetchall()
        conn.close()
        
        # Sort values by length descending to replace longer names first
        names = sorted(list(set([r[0] for r in rows if r[0]])), key=len, reverse=True)
        countries = sorted(list(set([r[1] for r in rows if r[1]])), key=len, reverse=True)
        
        for val in names + countries:
            if val in tokenized_text:
                token = f"TOKEN_PII_{token_counter}"
                replacements[token] = val
                tokenized_text = tokenized_text.replace(val, token)
                token_counter += 1
    except Exception as e:
        logger.warning(f"DB error during PII tokenization: {e}")
        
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
        
    prompt = SQL_SPECIALIST_PROMPT.format(schema=schema, question=question_with_context)
    response = llm.invoke(prompt)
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
        
        # Establish a strict read-only database connection
        conn = get_read_only_db_connection()
        conn.set_authorizer(read_only_authorizer)
        cursor = conn.cursor()
        cursor.execute(real_sql)
        
        # Get columns list from cursor description
        columns = [description[0] for description in cursor.description] if cursor.description else []
        
        # Cap row materialization at 100 rows to prevent memory exhaustion
        results = cursor.fetchmany(100)
        
        # Convert to list of tuples and redact PII columns from raw query results
        results_tuples = []
        for row in results:
            row_list = list(row)
            for idx, col in enumerate(columns):
                if col.lower() in ['name', 'customer_name', 'email', 'phone', 'address']:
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
        
    prompt = SQL_FIX_PROMPT.format(
        schema=schema,
        sql_query=state.get('sql_query', ''),
        error_message=err,
        question=question_with_context
    )
    response = llm.invoke(prompt)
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
