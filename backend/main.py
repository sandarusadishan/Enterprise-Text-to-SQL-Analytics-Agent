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

from fastapi import FastAPI, HTTPException, Security, Depends, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security.api_key import APIKeyHeader
from pydantic import BaseModel
from dotenv import load_dotenv

# Load environment variables
load_dotenv()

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

# Set baseline HTTP security headers on every response
@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["Content-Security-Policy"] = "default-src 'self'"
    response.headers["Strict-Transport-Security"] = "max-age=15552000; includeSubDomains"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "geolocation=(), microphone=(), camera=()"
    return response

# API Key Authentication Setup
API_KEY_NAME = "X-API-Key"
api_key_header = APIKeyHeader(name=API_KEY_NAME, auto_error=True)

# Fail fast at startup if no API key is configured - never fall back to a
# hardcoded, publicly-known credential.
BACKEND_API_KEY = os.environ.get("BACKEND_API_KEY")
if not BACKEND_API_KEY:
    raise RuntimeError(
        "BACKEND_API_KEY environment variable must be set - no hardcoded fallback is allowed."
    )

def verify_api_key(api_key: str = Security(api_key_header)):
    if api_key != BACKEND_API_KEY:
        logger.warning("Unauthenticated API access attempt.")
        raise HTTPException(status_code=403, detail="Could not validate credentials")
    return api_key

# In-Memory sliding window rate limiter (max 60 requests per minute per IP)
RATE_LIMIT_WINDOW = 60  # seconds
RATE_LIMIT_MAX_REQUESTS = 60
# Hard cap on distinct clients tracked at once so the store can't grow unbounded
RATE_LIMIT_MAX_TRACKED_CLIENTS = 10000
request_history = {}  # IP -> list of timestamps (pruned + size-bounded, see rate_limiter)

def _evict_stale_clients(now: float):
    """Bound the rate-limiter store: drop clients whose requests have fully
    aged out of the window, then hard-cap total tracked clients as a safety
    net, so the dict never grows without limit."""
    stale_ips = [
        ip for ip, timestamps in request_history.items()
        if not timestamps or now - timestamps[-1] >= RATE_LIMIT_WINDOW
    ]
    for ip in stale_ips:
        del request_history[ip]

    if len(request_history) > RATE_LIMIT_MAX_TRACKED_CLIENTS:
        overflow = len(request_history) - RATE_LIMIT_MAX_TRACKED_CLIENTS
        for ip in list(request_history.keys())[:overflow]:
            del request_history[ip]

def rate_limiter(request: Request):
    client_ip = request.client.host if request.client else "unknown"
    now = time.time()

    # Prune historical requests outside the time window
    timestamps = request_history.get(client_ip, [])
    timestamps = [t for t in timestamps if now - t < RATE_LIMIT_WINDOW]

    if len(timestamps) >= RATE_LIMIT_MAX_REQUESTS:
        logger.warning(f"Rate limit exceeded for client IP: {client_ip}")
        raise HTTPException(status_code=429, detail="Rate limit exceeded. Try again later.")

    timestamps.append(now)
    request_history[client_ip] = timestamps

    # Keep the in-memory store bounded instead of letting it grow forever
    if len(request_history) > RATE_LIMIT_MAX_TRACKED_CLIENTS:
        _evict_stale_clients(now)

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
def list_sessions():
    try:
        return get_all_sessions()
    except Exception as e:
        logger.error(f"Error listing sessions: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/sessions", dependencies=[Depends(verify_api_key)])
def start_session():
    try:
        session_id = str(uuid.uuid4())
        create_session(session_id, "New Chat")
        logger.info(f"Created session: {session_id}")
        return {"session_id": session_id, "session_name": "New Chat"}
    except Exception as e:
        logger.error(f"Error starting session: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.delete("/api/sessions/{session_id}", dependencies=[Depends(verify_api_key)])
def remove_session(session_id: str):
    try:
        delete_session(session_id)
        logger.info(f"Deleted session: {session_id}")
        return {"status": "success"}
    except Exception as e:
        logger.error(f"Error deleting session {session_id}: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/sessions/{session_id}/messages", dependencies=[Depends(verify_api_key)])
def list_messages(session_id: str):
    try:
        return get_session_messages(session_id)
    except Exception as e:
        logger.error(f"Error retrieving messages for session {session_id}: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/sessions/{session_id}/messages", dependencies=[Depends(verify_api_key)])
def send_message(session_id: str, data: MessageInput):
    try:
        question = data.question
        logger.info(f"Message received in session {session_id}, length={len(question)}")

        # Load existing messages to construct conversation history context
        existing_messages = get_session_messages(session_id)

        # Save user prompt
        save_message(session_id=session_id, role="user", content=question)

        # If this is the first message in the session, auto-rename the session
        if not existing_messages or len(existing_messages) == 0:
            rename_session(session_id, question[:36])

        # Format history string
        history_parts = []
        for msg in existing_messages:
            role_label = "User" if msg["role"] == "user" else "Assistant"
            history_parts.append(f"{role_label}: {msg['content']}")
        history_str = "\n".join(history_parts)

        # Run LangGraph Workflow
        initial_state = {
            "question": question,
            "sql_query": None,
            "column_names": None,
            "query_result": None,
            "error_message": None,
            "retry_count": 0,
            "insights": None,
            "chart_json": None,
            "history": history_str
        }

        final_output = agent_app.invoke(initial_state)

        # Format assistant content
        error_msg = final_output.get("error_message")
        if error_msg:
            assistant_content = f"❌ Execution Error: {error_msg}"
            result_json_str = None
        else:
            assistant_content = final_output.get("insights", "Here are the query results:")

            # Serialize column names and query results to JSON
            columns = final_output.get("column_names") or []
            rows = final_output.get("query_result") or []
            result_json_str = json.dumps({"columns": columns, "rows": rows})

        # Save assistant response
        save_message(
            session_id=session_id,
            role="assistant",
            content=assistant_content,
            sql_query=final_output.get("sql_query"),
            query_result_json=result_json_str
        )

        return {
            "role": "assistant",
            "content": assistant_content,
            "sql_query": final_output.get("sql_query"),
            "query_result_json": result_json_str
        }
    except Exception as e:
        logger.error(f"Error handling message in session {session_id}: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.delete("/api/customers/{customer_id}", dependencies=[Depends(verify_api_key)])
def remove_customer(customer_id: int):
    """Deletes a customer (satisfying Right to Erasure / GDPR)"""
    try:
        delete_customer(customer_id)
        logger.info(f"Customer {customer_id} deleted successfully.")
        return {"status": "success", "message": f"Customer {customer_id} deleted."}
    except Exception as e:
        logger.error(f"Error deleting customer {customer_id}: {e}")
        raise HTTPException(status_code=500, detail=str(e))

if __name__ == "__main__":
    import uvicorn
    reload_app = os.getenv("BACKEND_RELOAD", "true").lower() == "true"
    host = os.getenv("BACKEND_HOST", "127.0.0.1")
    port = int(os.getenv("BACKEND_PORT", "8000"))
    logger.info(f"Starting server on {host}:{port} (reload={reload_app})")
    uvicorn.run("main:app", host=host, port=port, reload=reload_app)
