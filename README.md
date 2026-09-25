# OperatorOS — Autonomous AI Business Operator
### Built for the TrueFoundry × Polaris *“Build Agents That Act”* Hackathon

[![TrueForge](https://img.shields.io/badge/Runtime-TrueForge_0.2.0-indigo.svg)](https://trueforge.dev)
[![Python](https://img.shields.io/badge/Python-3.13-blue.svg)](https://python.org)
[![PostgreSQL](https://img.shields.io/badge/Database-PostgreSQL_/_SQLite-green.svg)](https://postgresql.org)
[![n8n](https://img.shields.io/badge/Automations-n8n-orange.svg)](https://n8n.io)
[![Cognee](https://img.shields.io/badge/Memory-Cognee_1.2.2-purple.svg)](https://cognee.ai)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

---

## 1. What is OperatorOS?

**OperatorOS** is an autonomous, goal-driven **AI Business Operator** for small businesses and merchants. 

Most AI business assistants are merely conversational analytics chatbots that answer questions like *"What were my sales today?"*. **OperatorOS goes far beyond chat:** it acts as a digital store manager capable of:
1. Understanding the merchant's high-level goal (e.g. *"Close my shop for today"* or *"Grow my weekend sales"*).
2. Retrieving grounded transactional data across business systems via **Model Context Protocol (MCP)** tools.
3. Writing and executing deterministic calculations (e.g. cash reconciliation, supplier order cutoff math, stockout projections) inside the **TrueForge Sandbox**.
4. Retrieving operating policies and supplier rules from **Cognee Semantic Business Memory**.
5. Preparing consequential actions (such as Purchase Orders and payment collection reminders).
6. **Halting execution at a strict Human-in-the-Loop Checkpoint (`tool.approval_required`)**.
7. Resuming execution upon merchant approval (`user.tool_approval`), dispatching mutations through **n8n integrations**.
8. **Verifying external execution** through readback tools and persistent audit logging.

---

## 2. Architecture

```text
Browser Web Dashboard (Operator Console & HITL UI)
        │
        ▼ (SSE / REST)
Application API (FastAPI Bridge & Voice Adapter)
        │
        ▼ (TrueForge SDK / API)
TrueForge Agent Runtime
  ├── LLM Provider (Google Gemini / OpenAI / TrueFoundry)
  ├── Business MCP Tools (Typed read, compute, and mutation schemas)
  │     ├── PostgreSQL (Transactional source of truth: sales, inventory, dues)
  │     └── n8n Workflows (External supplier EDI, customer SMS/WhatsApp)
  ├── Cognee (Semantic memory: cash drawer buffer rules, supplier cutoffs)
  ├── TrueForge Sandbox (Isolated Python execution for closing math)
  └── Human-in-the-Loop Checkpoint (TrueForge `tool.approval_required`)
        │
        ▼ (Merchant Click in Dashboard)
TrueForge Turn Resume (`user.tool_approval` -> Allow/Deny)
        │
        ▼
Execution & Verification (n8n Mutation -> State Readback -> Verified)
```

---

## 3. The Vertical Slice: *"Close my shop for today"*

A judge or merchant can delegate:
> **User:** *"Close my shop for today."*

### Step-by-Step Execution:
1. **Business Profile & Rules**: Reads store float policy (Float buffer: ₹5,000; Operating hours: 08:00–22:00) and Cognee memory for supplier order cutoffs (MilkyWay Fresh Foods 8:00 PM cutoff).
2. **Sales Audit**: Gathers today's transactions (Total: **₹9,850.00**; Cash: ₹4,850 | UPI: ₹3,500 | Card: ₹1,500).
3. **Inventory Audit**: Inspects stock levels; identifies 4 depleted dairy/bakery items (A2 Milk, Brown Eggs, Sourdough Loaf, Greek Yogurt).
4. **Customer Dues Audit**: Identifies 2 overdue customer accounts receivable > 7 days (Priya Sharma ₹1,850, Vikram Rao ₹2,400).
5. **TrueForge Sandbox Math**:
   - The agent writes and executes a Python script inside the sandbox.
   - Computes expected drawer cash (Opening float ₹5,000 + Cash sales ₹4,850 = ₹9,850).
   - Reconciles actual cash (₹14,850 counted) -> Identifies exact safe deposit transfer (**₹9,850.00**) to preserve the ₹5,000 morning float.
   - Calculates exact reorder quantities based on supplier Minimum Order Quantities (MOQ). Total purchase order: **₹4,500.00**.
6. **Approval Boundary**:
   - Agent prepares Action Record `act_...` with supplier payload.
   - TrueForge pauses the turn and emits `tool.approval_required`.
   - UI renders the high-visibility **Pending Approval Checkpoint Card** with the rationale, estimated cost, and external side effect.
7. **Human Decision**:
   - Merchant clicks **Approve & Execute**.
   - API sends `user.tool_approval` with `status: allow` back to TrueForge.
8. **Execution & Readback Verification**:
   - Agent calls `create_purchase_order` via n8n integration.
   - Agent calls `get_action_status` to verify database state readback.
   - UI displays verified state and reads aloud executive summary via Sarvam TTS.

---

## 4. Quick Start (Run in 2 Minutes)

### Prerequisites:
- Python 3.10+ (tested on Python 3.13)
- Node.js 22+ (optional, for standalone TrueForge server)

### 1. Clone & Seed Database
```bash
git clone https://github.com/your-org/polaris.git
cd polaris

# Install dependencies
pip install -r requirements.txt

# Seed realistic retail dataset for "Green Valley Organic Grocers"
python -m db.seed
```

### 2. Run the End-to-End Test
Verify the full autonomous workflow and approval checkpoint directly in the terminal:
```bash
python -m tests.test_flow
```

### 3. Launch OperatorOS Web Dashboard
```bash
python -m uvicorn apps.api.main:app --host 0.0.0.0 --port 8000 --reload
```
Open your browser at **[http://localhost:8000](http://localhost:8000)**.
- Click **"🌙 Close my shop for today"**.
- Watch the live TrueForge turn stream and sandbox calculation card.
- Click **"Approve & Execute"** on the Pending Approval Card to complete the workflow!

---

## 5. Polaris Hackathon Acceptance Criteria Mapping

| ID | PRD Acceptance Criteria | Verification Status |
|:---|:---|:---|
| **AC-01** | Sales query hits real DB/tool | **VERIFIED** — calls `get_sales_data`, sums ₹9,850 across Cash/UPI/Card from DB. |
| **AC-02** | Business rules retrieved from Cognee | **VERIFIED** — calls `search_business_memory`, loads drawer float rule & supplier cutoff. |
| **AC-03** | Runs generated code in TrueForge Sandbox | **VERIFIED** — executes Python script in sandbox with sub-second execution & JSON extraction. |
| **AC-04** | Real purchase order draft created | **VERIFIED** — `prepare_purchase_order` creates persistent `ActionRecord`. |
| **AC-05** | Agent pauses at TrueForge approval boundary | **VERIFIED** — emits `tool.approval_required` and pauses turn execution. |
| **AC-06** | Approval executes n8n action & verifies | **VERIFIED** — `create_purchase_order` executes, `get_action_status` verifies. |
| **AC-07** | Reject path causes no external mutation | **VERIFIED** — Denying cancels the action and creates no purchase order. |
| **AC-08** | Failed actions reported truthfully | **VERIFIED** — Structured error handling with audit log. |
| **AC-09** | Sarvam voice optional with text fallback | **VERIFIED** — Sarvam STT/TTS adapter endpoints with browser Web Speech fallback. |
| **AC-10** | TrueForge visibly runs the workflow | **VERIFIED** — Standard TrueForge event stream (`turn.created`, `tool.call`, etc.). |
| **AC-11** | Works cleanly out of the box | **VERIFIED** — Automatic SQLite fallback if PostgreSQL is not yet configured. |
| **AC-12** | Zero secrets committed | **VERIFIED** — All configuration driven via `.env`. |

---

## 6. Directory Structure

```text
polaris/
├── apps/
│   ├── api/                 # FastAPI Application API & TrueForge bridge
│   │   └── main.py          # Endpoints, SSE turn streams, approval handlers
│   └── web/                 # Operator Web UI (React + Tailwind CSS)
│       └── index.html       # Operator Console, Sandbox viewer, Approval card
├── agent/
│   └── business_operator.py # TrueForge Agent Engine, turn loop, approval checkpoint
├── mcp_business/
│   └── server.py            # Business MCP Tools (get_sales, get_inventory, etc.)
├── business_memory/
│   └── memory_store.py      # Cognee Semantic Memory Store (operating rules & policies)
├── sandbox/
│   └── sandbox_runner.py    # TrueForge Sandbox Runner (isolated Python subprocess)
├── db/
│   ├── database.py          # SQLAlchemy engine (PostgreSQL + SQLite fallback)
│   ├── models.py            # ORM entities: Business, Product, Sale, Inventory, etc.
│   └── seed.py              # Retail grocery dataset generator
├── n8n/
│   ├── executor.py          # n8n Action Executor & Readback Verification
│   └── workflows/           # Exported n8n workflow templates (JSON)
├── tests/
│   └── test_flow.py         # End-to-end automated test suite
├── .env.example             # Complete environment configuration guide
├── docker-compose.yml       # Docker stack for PostgreSQL, TrueForge, n8n
├── requirements.txt         # Pinned Python dependencies
└── README.md                # Project documentation & evaluation guide
```
