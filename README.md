<div align="center">

# 🤖 OmniQuery | Enterprise Multi-Agent Text-to-SQL & BI Analytics Platform

[![LangGraph](https://img.shields.io/badge/Orchestration-LangGraph-orange.svg)](https://github.com/langchain-ai/langgraph)
[![FastAPI](https://img.shields.io/badge/Backend-FastAPI-009688.svg)](https://fastapi.tiangolo.com/)
[![React](https://img.shields.io/badge/Frontend-React_19_%2B_Vite-61DAFB.svg)](https://react.dev/)
[![Groq](https://img.shields.io/badge/LLM_Inference-Groq_Cloud-f55036.svg)](https://groq.com/)
[![SQLite](https://img.shields.io/badge/Database-SQLite3_Enterprise-003B57.svg)](https://www.sqlite.org/)
[![License](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

<p align="center">
  <b>A stateful, production-grade Multi-Agent System that transforms natural language business queries into verified SQL, executes them safely, heals syntax errors in real-time, and generates executive business insights alongside interactive data visualizations.</b>
</p>

</div>

---

## 📑 Table of Contents
- [Overview](#-overview)
- [Multi-Agent Architecture](#-multi-agent-architecture)
- [Specialist Agents & Nodes](#-specialist-agents--nodes)
- [Key Features & Enterprise Guardrails](#-key-features--enterprise-guardrails)
- [Tech Stack](#-tech-stack)
- [Repository Structure](#-repository-structure)
- [Quickstart & Local Setup](#-quickstart--local-setup)
- [API Reference](#-api-reference)
- [Automated Testing](#-automated-testing)
- [License](#-license)

---

## 🌟 Overview

Traditional Text-to-SQL tools crash when an LLM hallucinates column names or produces invalid SQL syntax. Furthermore, raw database results are often delivered without context, business relevance, or visual representation.

**OmniQuery** solves this by decomposing the analytical pipeline into an **Autonomous Multi-Agent System** using **LangGraph**. It features:
* **Real-time Self-Correction:** Detects database execution errors and repairs queries on the fly without user intervention.
* **Parallel Fan-Out Execution:** Generates natural language business insights and Plotly chart configurations simultaneously to minimize latency.
* **Zero PII Exposure:** Automatically tokenizes and masks personally identifiable information (PII) before queries ever reach cloud LLM endpoints.
* **Strict Security Guardrails:** Enforces SQLite connection-level read-only authorizers, tenant isolation, and sliding-window rate limiters.

---

## 🏗️ Multi-Agent Architecture

```mermaid
graph TD
    User([👤 User / Session Thread]) --> API[FastAPI Gateway]
    API --> Agent1[🗄️ Agent 1: SQL Specialist Agent]
    
    Agent1 --> DBTool[(🛡️ Tool: SQLite Read-Only Engine)]
    
    DBTool -->|⚠️ Runtime Error / Retry < 3| SelfHeal[🔧 Agent 1b: Self-Healing SQL Specialist]
    SelfHeal --> DBTool
    
    DBTool -->|⛔ Max Retries Exceeded| Combiner[📦 Combiner / Aggregator Node]
    
    subgraph Parallel Fan-Out Execution
        DBTool -->|✅ Execution Succeeded| Agent2[📊 Agent 2: Business Analyst Agent]
        DBTool -->|✅ Execution Succeeded| Agent3[📈 Agent 3: Visualization Specialist Agent]
    end
    
    subgraph Parallel Fan-In Aggregation
        Agent2 --> Combiner
        Agent3 --> Combiner
    end
    
    Combiner --> Response([✨ Unified JSON Response Contract])
    Response --> UI([💻 Modern React Frontend])
```

---

## 👥 Specialist Agents & Nodes

| Agent / Node | Technology | Primary Responsibilities |
| :--- | :--- | :--- |
| 🗄️ **1. SQL Specialist Agent** | LangGraph + Groq (`groq/compound`) | Analyzes schema metadata, crafts schema-isolated SQLite SELECT queries, and manages tokenized PII preservation. |
| 🔧 **1b. Self-Healing Specialist** | LangGraph Node | Captures database execution error traces, analyzes the failed query against schema constraints, and applies self-correcting logic (up to 3 retries). |
| 📊 **2. Business Analyst Agent** | LangGraph + Groq | Interprets tabular result sets and formulates executive-level summaries, key driver analyses, and standardizes currency to **LKR (`Rs.`)**. |
| 📈 **3. Visualization Specialist** | Plotly Express + Pandas | Evaluates column datatypes and metric ranges to produce responsive, interactive Bar and Line chart specifications. |
| 📦 **4. Combiner Node (Fan-In)** | LangGraph Aggregator | Consolidates parallel outputs into the exact contract expected by the API and React client. |

---

## 🛡️ Key Features & Enterprise Guardrails

### 1. 🔄 Self-Healing SQL Feedback Loop
When invalid syntax or missing columns occur, OmniQuery feeds the exact database error back into the agent's state, enabling the LLM to inspect its mistake, correct the query, and retry automatically.

### 2. 🔒 In-Flight PII Tokenization & Redaction
* **Pre-Execution:** Customer names and emails in the user prompt are replaced with tokens (e.g. `TOKEN_PII_0`) so sensitive data is never sent to the LLM.
* **Execution:** Real values are restored right before hitting the local database.
* **Post-Execution:** Customer names/emails in result logs and historical records are masked with `[REDACTED]`.

### 3. 🛡️ SQLite Connection Authorizers & SQL Injection Defense
Database operations are locked to read-only via `sqlite3.set_authorizer(read_only_authorizer)`. Destructive statements like `DROP`, `DELETE`, `UPDATE`, `INSERT`, `ALTER`, and `ATTACH` are blocked directly at the database driver level.

### 4. 🗂️ Schema Metadata Isolation
Internal system tables (`sessions`, `chat_messages`, `query_history`) are isolated from the LLM schema context, ensuring the agent reasons solely over business domain tables (`products`, `sales`, `customers`).

### 5. 👥 Multi-Tenancy & Owner Isolation
All sessions, messages, and operations are partitioned using the `X-Owner-ID` header, preventing cross-tenant data leakage in multi-user environments.

### 6. 📊 Modern Glassmorphic UI & Interactive BI
* **Interactive Charting:** Dynamic Plotly Bar and Line charts.
* **Sortable Data Tables:** Clean, paginated query results.
* **One-Click CSV Export:** Export queries and results directly to CSV format.
* **Multi-Session Management:** Auto-renaming chat threads, search filter, pinning (📌), and delete options.
* **Theme Support:** Modern responsive Dark and Light modes.

---

## 💻 Tech Stack

- **Backend:** Python 3.10+, FastAPI, Uvicorn, SQLite3, Pandas, Plotly.
- **Agentic Framework:** LangGraph, LangChain Groq.
- **Frontend:** React 19, Vite, Lucide React, Axios, Vanilla CSS.
- **Security:** API Key Authentication, Sliding-Window Rate Limiting (60 req/min), CSP Headers.

---

## 📁 Repository Structure

```
.
├── backend/
│   ├── agent/
│   │   ├── __init__.py
│   │   ├── graph.py            # Backward-compatible agent exports
│   │   ├── nodes.py            # Specialist Agent implementations
│   │   ├── prompts.py          # System prompts for all agents
│   │   ├── state.py            # Shared AgentState TypedDict
│   │   └── workflow.py         # Multi-Agent StateGraph with Fan-Out/Fan-In
│   ├── database/
│   │   ├── connection.py       # Read-only & read-write DB connections
│   │   └── schema.py           # DDL, business schemas, session storage
│   ├── tests/
│   │   └── test_agent_pipeline.py # Comprehensive unit test suite
│   ├── company_sales.db        # SQLite enterprise database
│   ├── main.py                 # FastAPI application & REST endpoints
│   ├── requirements.txt        # Python package dependencies
│   └── setup_db.py             # Database seed & migration script
├── frontend/
│   ├── src/
│   │   ├── components/         # ChatFeed, Sidebar, SystemControls, etc.
│   │   ├── App.jsx             # Main application layout & state
│   │   ├── index.css           # Modern design tokens & glassmorphic styles
│   │   └── main.jsx            # React root mount
│   ├── package.json            # Node.js dependencies
│   └── vite.config.js          # Vite build configuration
├── run_all.bat                 # One-click Windows development startup
└── README.md                   # Project documentation
```

---

## 🚀 Quickstart & Local Setup

### Prerequisites
- **Python 3.10+**
- **Node.js 18+** & `npm`
- **Groq API Key** ([Get a free key at Groq Console](https://console.groq.com/))

---

### Option A: One-Click Startup (Windows)

Simply double-click the **`run_all.bat`** file in the root directory. This will automatically:
1. Initialize the Python virtual environment and install backend dependencies.
2. Initialize and seed the SQLite database.
3. Start the FastAPI backend server on `http://localhost:8000`.
4. Start the React Vite frontend server on `http://localhost:5173`.

---

### Option B: Manual Setup

#### 1. Backend Setup
```bash
# Navigate to backend
cd backend

# Create and activate virtual environment
python -m venv venv
# On Windows:
.\venv\Scripts\activate
# On Linux/macOS:
source venv/bin/activate

# Install dependencies
pip install -r requirements.txt

# Create environment configuration
cp .env.example .env
```

Configure your `backend/.env` file:
```env
GROQ_API_KEY=gsk_your_groq_api_key_here
BACKEND_API_KEY=dev-api-key-12345
BACKEND_ADMIN_KEY=admin-secret-key-999
ALLOWED_CORS_ORIGINS=http://localhost:5173,http://127.0.0.1:5173
LLM_TIMEOUT=30.0
```

Initialize the database and run the server:
```bash
python setup_db.py
python main.py
```
*Backend runs at `http://localhost:8000` (API Docs: `http://localhost:8000/docs`)*

#### 2. Frontend Setup
```bash
# Open a new terminal and navigate to frontend
cd frontend

# Install dependencies
npm install

# Create environment configuration
cp .env.example .env
```

Configure your `frontend/.env` file:
```env
VITE_API_BASE=http://localhost:8000/api
VITE_API_KEY=dev-api-key-12345
```

Start the Vite development server:
```bash
npm run dev
```
*Frontend runs at `http://localhost:5173`*

---

## 📡 API Reference

| Method | Endpoint | Description | Auth Required |
| :--- | :--- | :--- | :--- |
| `GET` | `/health` | Health probe & DB connectivity check | None |
| `GET` | `/api/sessions` | List all sessions for current owner | `X-API-Key` |
| `POST` | `/api/sessions` | Create a new session thread | `X-API-Key` |
| `DELETE`| `/api/sessions/{id}` | Delete a specific session thread | `X-API-Key` |
| `GET` | `/api/sessions/{id}/messages` | Retrieve message history for a session | `X-API-Key` |
| `POST` | `/api/sessions/{id}/messages` | Send a question to the Multi-Agent System | `X-API-Key` |
| `DELETE`| `/api/customers/{id}` | GDPR customer data deletion & scrubbing | `X-Admin-Key` |

---

## 🧪 Automated Testing

OmniQuery includes a comprehensive automated test suite covering SQLite authorizers, PII redaction logic, multi-agent fan-out routing, self-healing retries, and combiner aggregation.

Run the test suite with:
```bash
cd backend
python -m unittest discover -s tests
```

Expected Output:
```
Ran 9 tests in 0.810s
OK
```

---

## 📄 License

This project is licensed under the MIT License — see the [LICENSE](LICENSE) file for details.
