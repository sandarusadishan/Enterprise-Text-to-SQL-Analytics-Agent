import uuid
import json
import sys
import os
import time
import logging

# Force standard output to UTF-8 to prevent charmap UnicodeEncodeError on Windows
if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8')
if hasattr(sys.stderr, 'reconfigure'):
    sys.stderr.reconfigure(encoding='utf-8')

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout)
    ]
)
logger = logging.getLogger("omniquery.api")

from fastapi import FastAPI, HTTPException, Security, Depends, Request, Header
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security.api_key import APIKeyHeader
from pydantic import BaseModel
from dotenv import load_dotenv

# Load environment variables (override=True ensures live reload picks up changes)
load_dotenv(override=True)

from database.schema import (
    create_session,
    get_all_sessions,
    delete_session,
    save_message,
    get_session_messages,
    rename_session,
    delete_customer
)
from agent.graph import agent_app

app = FastAPI(title="OmniQuery API", version="1.0.0")

# Enable CORS for the allowed origins
origins_str = os.getenv("ALLOWED_CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173")
origins = [origin.strip() for origin in origins_str.split(",") if origin.strip()]
logger.info(f"Configured CORS allowed origins: {origins}")

app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Build the Content-Security-Policy's connect-src from the same
# ALLOWED_CORS_ORIGINS used for CORS above, instead of hardcoding dev-only
# localhost ports - this way CSP automatically tracks whatever real
# frontend origin(s) an operator configures for production.
_csp_connect_src = " ".join(origins) if origins else ""
CONTENT_SECURITY_POLICY = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
    "font-src 'self' https://fonts.gstatic.com; "
    "img-src 'self' data:; "
    f"connect-src 'self'{(' ' + _csp_connect_src) if _csp_connect_src else ''};"
)

# HTTP Security Headers Middleware
@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    response = await call_next(request)
    # Content Security Policy (script-src has no 'unsafe-inline'; connect-src is
    # derived from the configured ALLOWED_CORS_ORIGINS, not hardcoded dev ports)
    response.headers["Content-Security-Policy"] = CONTENT_SECURITY_POLICY
    response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "geolocation=(), microphone=(), camera=()"
    return response

# API Key Authentication Setup
API_KEY_NAME = "X-API-Key"
api_key_header = APIKeyHeader(name=API_KEY_NAME, auto_error=True)

def verify_api_key(api_key: str = Security(api_key_header)):
    expected_key = os.getenv("BACKEND_API_KEY")
    if not expected_key:
        logger.error("BACKEND_API_KEY is not configured in the server environment.")
        raise HTTPException(status_code=500, detail="API security is not configured on this server.")
    if api_key != expected_key:
        logger.warning("Unauthenticated API access attempt.")
        raise HTTPException(status_code=403, detail="Could not validate credentials")
    return api_key

# Admin API Key Authentication (for GDPR deletes)
ADMIN_KEY_NAME = "X-Admin-Key"
admin_key_header = APIKeyHeader(name=ADMIN_KEY_NAME, auto_error=True)

def verify_admin_key(admin_key: str = Security(admin_key_header)):
    expected_admin_key = os.getenv("BACKEND_ADMIN_KEY")
    if not expected_admin_key:
        logger.error("BACKEND_ADMIN_KEY is not configured in the server environment.")
        raise HTTPException(status_code=500, detail="Admin operations are not configured on this server.")
    if admin_key != expected_admin_key:
        logger.warning("Unauthorized admin API access attempt.")
        raise HTTPException(status_code=403, detail="Could not validate admin credentials")
    return admin_key

# Tenant/Owner Binding Header check
def get_owner_id(x_owner_id: str = Header(default="default-owner")):
    return x_owner_id

# In-Memory sliding window rate limiter (max 60 requests per minute per IP)
RATE_LIMIT_WINDOW = 60  # seconds
RATE_LIMIT_MAX_REQUESTS = 60
request_history = {}  # IP -> list of timestamps

def rate_limiter(request: Request):
    client_ip = request.client.host if request.client else "unknown"
    now = time.time()
    
    # Prune expired IP keys to prevent unbounded memory leaks
    expired_ips = []
    for ip, ts_list in request_history.items():
        pruned = [t for t in ts_list if now - t < RATE_LIMIT_WINDOW]
        if not pruned:
            expired_ips.append(ip)
        else:
            request_history[ip] = pruned
            
    for ip in expired_ips:
        request_history.pop(ip, None)
        
    # Process current client IP
    timestamps = request_history.get(client_ip, [])
    if len(timestamps) >= RATE_LIMIT_MAX_REQUESTS:
        logger.warning(f"Rate limit exceeded for client IP: {client_ip}")
        raise HTTPException(status_code=429, detail="Rate limit exceeded. Try again later.")
        
    timestamps.append(now)
    request_history[client_ip] = timestamps

# Apply rate limiting globally to the FastAPI app
app.router.dependencies.append(Depends(rate_limiter))

class MessageInput(BaseModel):
    question: str

@app.get("/health")
def health_check():
    """Unauthenticated health probe to check server status and database connectivity"""
    try:
        from database.connection import get_db_connection
        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT 1")
        cursor.fetchone()
        conn.close()
        return {"status": "healthy", "database": "connected"}
    except Exception as e:
        logger.error(f"Health check failed: {e}")
        raise HTTPException(status_code=503, detail=f"Unhealthy: {str(e)}")

@app.get("/api/sessions", dependencies=[Depends(verify_api_key)])
def list_sessions(owner_id: str = Depends(get_owner_id)):
    try:
        return get_all_sessions(owner_id)
    except Exception as e:
        logger.error(f"Error listing sessions: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/sessions", dependencies=[Depends(verify_api_key)])
def start_session(owner_id: str = Depends(get_owner_id)):
    try:
        session_id = str(uuid.uuid4())
        create_session(session_id, "New Chat", owner_id)
        logger.info(f"Created session: {session_id} for owner: {owner_id}")
        return {"session_id": session_id, "session_name": "New Chat"}
    except Exception as e:
        logger.error(f"Error starting session: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.delete("/api/sessions/{session_id}", dependencies=[Depends(verify_api_key)])
def remove_session(session_id: str, owner_id: str = Depends(get_owner_id)):
    try:
        delete_session(session_id, owner_id)
        logger.info(f"Deleted session: {session_id} for owner: {owner_id}")
        return {"status": "success"}
    except Exception as e:
        logger.error(f"Error deleting session {session_id}: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/sessions/{session_id}/messages", dependencies=[Depends(verify_api_key)])
def list_messages(session_id: str, owner_id: str = Depends(get_owner_id)):
    try:
        return get_session_messages(session_id, owner_id)
    except Exception as e:
        logger.error(f"Error retrieving messages for session {session_id}: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/sessions/{session_id}/messages", dependencies=[Depends(verify_api_key)])
def send_message(session_id: str, data: MessageInput, owner_id: str = Depends(get_owner_id)):
    try:
        question = data.question
        # Scrub logs to prevent PII leaks
        from agent.nodes import scrub_log_text
        logger.info(f"Message received in session {session_id}: '{scrub_log_text(question)}'")
        
        # Load existing messages (filtered by owner). Only the most recent 10
        # are fetched at the DB layer (that's all that's used for context below),
        # instead of loading the entire session history on every chat turn.
        existing_messages = get_session_messages(session_id, owner_id, limit=10)
        
        # Save user prompt
        save_message(session_id=session_id, role="user", content=question)
        
        # If this is the first message in the session, auto-rename the session
        if not existing_messages or len(existing_messages) == 0:
            rename_session(session_id, question[:36], owner_id)
            
        # Format history string (keep only last 10 messages to limit token usage)
        history_parts = []
        recent_messages = existing_messages[-10:] if existing_messages else []
        for msg in recent_messages:
            role_label = "User" if msg["role"] == "user" else "Assistant"
            history_parts.append(f"{role_label}: {msg['content']}")
        history_str = "\n".join(history_parts)
        
        # Run Multi-Agent LangGraph Workflow
        initial_state = {
            "question": question,
            "session_id": session_id,
            "sql_query": None,
            "column_names": None,
            "query_result": None,
            "sql_error": None,
            "error_message": None,
            "retry_count": 0,
            "business_insights": None,
            "insights": None,
            "chart_config": None,
            "chart_json": None,
            "final_response": None,
            "history": history_str,
            "pii_replacements": None
        }
        
        final_output = agent_app.invoke(initial_state)
        final_response = final_output.get("final_response") or {}
        
        # Extract assistant content and query results from Multi-Agent payload
        error_msg = final_output.get("sql_error") or final_output.get("error_message")
        if error_msg:
            assistant_content = f"❌ Execution Error: {error_msg}"
            result_json_str = None
        else:
            assistant_content = (
                final_response.get("content") 
                or final_output.get("business_insights") 
                or final_output.get("insights") 
                or "Here are the query results:"
            )
            
            # Serialize column names and query results to JSON (already redacted by execute_sql_node)
            columns = final_output.get("column_names") or []
            rows = final_output.get("query_result") or []
            result_json_str = json.dumps({"columns": columns, "rows": rows}) if columns else None
            
        sql_query = final_response.get("sql_query") or final_output.get("sql_query")
        
        # Save assistant response
        save_message(
            session_id=session_id,
            role="assistant",
            content=assistant_content,
            sql_query=sql_query,
            query_result_json=result_json_str
        )
        
        return {
            "role": "assistant",
            "content": assistant_content,
            "sql_query": sql_query,
            "query_result_json": result_json_str
        }
    except Exception as e:
        logger.error(f"Error handling message in session {session_id}: {scrub_log_text(str(e))}")
        raise HTTPException(status_code=500, detail=str(e))

@app.delete("/api/customers/{customer_id}", dependencies=[Depends(verify_admin_key)])
def remove_customer(customer_id: int):
    """Deletes a customer securely (restricted to Admin users only)"""
    try:
        result = delete_customer(customer_id)
        if result and result.get("status") == "partial":
            logger.warning(
                f"Customer {customer_id} deleted, but PII scrub was incomplete for "
                f"message ids: {result.get('unscrubbed_message_ids')}"
            )
            return {
                "status": "partial",
                "message": f"Customer {customer_id} deleted, but some historical records may not be fully scrubbed. See server logs.",
                "unscrubbed_message_ids": result.get("unscrubbed_message_ids")
            }
        logger.info(f"Customer {customer_id} deleted successfully.")
        return {"status": "success", "message": f"Customer {customer_id} deleted."}
    except Exception as e:
        logger.error(f"Error deleting customer {customer_id}: {e}")
        raise HTTPException(status_code=500, detail=str(e))

if __name__ == "__main__":
    import uvicorn
    # Default to NO auto-reload when BACKEND_RELOAD is unset - reload is a
    # dev-only mode that wastes resources and can restart the app mid-request
    # in production. Set BACKEND_RELOAD=true explicitly for local development.
    reload_app = os.getenv("BACKEND_RELOAD", "false").lower() == "true"
    host = os.getenv("BACKEND_HOST", "127.0.0.1")
    port = int(os.getenv("BACKEND_PORT", "8000"))
    logger.info(f"Starting server on {host}:{port} (reload={reload_app})")
    uvicorn.run("main:app", host=host, port=port, reload=reload_app)
