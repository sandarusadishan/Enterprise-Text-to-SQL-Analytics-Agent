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

# 1. SQL Generation Node
def generate_sql_node(state: AgentState) -> AgentState:
    log_info(f"[Node 1: Generate SQL] Question: '{state['question']}'")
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
        
    prompt = SQL_GENERATION_PROMPT.format(schema=schema, question=question_with_context)
    response = llm.invoke(prompt)
    raw_sql = get_content_text(response.content).strip()
    
    # Strip markdown block decorations if generated
    cleaned_sql = re.sub(r'```sql|```', '', raw_sql).strip()
    
    log_info(f"Generated SQL: {cleaned_sql}")
    return {
        "sql_query": cleaned_sql,
        "error_message": None,
        "pii_replacements": replacements
    }

# 2. Database Execution Node
def execute_sql_node(state: AgentState) -> AgentState:
    log_info("[Node 2: Execute SQL] Running Query...")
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
        
        log_info(f"Executed Successfully! Rows fetched: {len(results_tuples)}")
        return {
            "query_result": results_tuples,
            "column_names": columns,
            "error_message": None
        }
    except Exception as e:
        scrubbed_err = scrub_log_text(str(e))
        log_error(f"SQL Execution Failed: {scrubbed_err}")
        return {
            "error_message": scrubbed_err,
            "retry_count": state.get("retry_count", 0) + 1
        }

# 3. Self-Correction Node
def fix_sql_node(state: AgentState) -> AgentState:
    log_warning(f"[Node 3: Self-Correction] Fixing SQL Error: {state['error_message']}")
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
        sql_query=state['sql_query'],
        error_message=state['error_message'],
        question=question_with_context
    )
    response = llm.invoke(prompt)
    fixed_sql = re.sub(r'```sql|```', '', get_content_text(response.content).strip()).strip()
    log_info(f"Corrected SQL: {fixed_sql}")
    
    return {
        "sql_query": fixed_sql,
        "error_message": None
    }

# 4. Analytics & Visualization Node
def generate_analytics_node(state: AgentState) -> AgentState:
    log_info("[Node 4: Analytics & Insights] Generating Insights & Chart...")
    results = state.get("query_result")
    columns = state.get("column_names")
    
    if not results or not columns:
        return {"insights": "No data found to generate analytics.", "chart_json": None}

    # Build DataFrame from db rows (already redacted by execute_sql_node)
    df = pd.DataFrame(results, columns=columns)
    
    replacements = state.get("pii_replacements") or {}
    tokenized_question, _ = tokenize_pii(state['question'])
    
    # Prompt Gemini for text summary insights (all query results and inputs are PII-free)
    prompt = ANALYTICS_PROMPT.format(question=tokenized_question, data_df=df.to_string(index=False))
    insights_response = get_content_text(llm.invoke(prompt).content).strip()
    
    # Restore PII tokens back to original values in the final insights response
    real_insights = restore_pii(insights_response, replacements)
    
    # Generate Interactive Plotly Fig Config if valid columns are present
    fig = None
    if len(df.columns) >= 2 and len(df) > 0:
        x_col = df.columns[1] if len(df.columns) > 1 else df.columns[0]
        y_col = df.columns[-1]
        
        if pd.api.types.is_numeric_dtype(df[y_col]):
            fig = px.bar(df, x=x_col, y=y_col, title=f"{y_col} by {x_col}", template="plotly_white")
    
    log_info("Analytics & Visualizations Ready!")
    return {
        "insights": real_insights,
        "chart_json": fig
    }
