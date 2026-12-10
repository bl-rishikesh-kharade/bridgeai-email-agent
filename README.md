# BridgeAI – Autonomous Email & Mailbox Intelligence Agent

[![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115+-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![React 19](https://img.shields.io/badge/React-19.0-61DAFB?logo=react&logoColor=black)](https://react.dev/)
[![TypeScript](https://img.shields.io/badge/TypeScript-5.7-3178C6?logo=typescript&logoColor=white)](https://www.typescriptlang.org/)
[![PostgreSQL](https://img.shields.io/badge/PostgreSQL-pgvector-4169E1?logo=postgresql&logoColor=white)](https://neon.tech/)
[![Google GenAI](https://img.shields.io/badge/Google%20GenAI-Gemini%20Flash%20Lite-4285F4?logo=google&logoColor=white)](https://ai.google.dev/)
[![Deploy: Vercel](https://img.shields.io/badge/Deploy-Vercel-000000?logo=vercel&logoColor=white)](https://bridgeai-email-agent.vercel.app)

BridgeAI is an intelligent email and workflow assistant built on **FastAPI**, **React 19**, **Google GenAI SDK (`gemini-3.1-flash-lite`)** (with optional single-model **Groq** support via `LLM_PROVIDER`), **FastEmbed (`BAAI/bge-small-en-v1.5`)**, and **Neon PostgreSQL + `pgvector`**. It connects securely to Gmail via OAuth 2.0, executes bounded tool calling for mailbox search, ranking, and summarization, and maintains persistent conversation history, response caching, and adaptive importance learning.

---

## Live Demo & Repositories

- **Live Production App**: [https://bridgeai-email-agent.vercel.app](https://bridgeai-email-agent.vercel.app)
- **GitHub Repository**: [https://github.com/bl-rishikesh-kharade/bridgeai-email-agent](https://github.com/bl-rishikesh-kharade/bridgeai-email-agent)

---

## Key Capabilities

- **Single-Model Autonomous Tool Calling**: Direct integration with Google GenAI (`gemini-3.1-flash-lite`) or Groq (`openai/gpt-oss-120b`) using strictly typed tool declarations (`query_mailbox_knowledge`, `filter_unread_emails`, `search_emails`, `list_recent_emails`, `show_emails_by_ids`, `get_email`, `review_email`, `get_mailbox_stats`). Enforces `max_tool_calls = 5` with zero silent model fallbacks.
- **Hybrid Index, Delta Sync & Vector Search**:
  - **PostgreSQL + `pgvector` HNSW**: Stores indexed email summaries alongside **384-dimensional local FastEmbed CPU embeddings** (`BAAI/bge-small-en-v1.5`) — zero external embedding API latency or quota cost.
  - **Label-Only History Delta Sync**: Uses Gmail History API (`fetch_history_delta`) to reflect newly arrived mail, read/unread changes, stars, and deletions in SQL without refetching full message bodies.
  - **Background & Cron Sync**: Runs a local background worker on startup and exposes `/api/sync/cron` + `/api/sync/now` for incremental mailbox backfill.
- **Persistent Conversations, Caching & Adaptive Ranking**:
  - **Conversation Persistence**: Stores multi-turn threads and active topic/sender/card context in Postgres (`conversations`, `conversation_messages`) for seamless page reloads.
  - **Versioned Response Cache**: Caches knowledge-digest responses in `response_cache` keyed by query context and `mailbox_version`.
  - **Adaptive Ranker (`email_ranker.py`)**: Prioritizes human correspondence, user mentions, starred threads, learned sender affinity, and topic exemplars while filtering automated/promotional bulk blasts without trusting Gmail's `IMPORTANT` label on promos.
- **Offline Email Summarization & Meeting Detection (`email_summary.py`)**:
  - Pure local 4-stage HTML/CSS stripper, notification wrapper cleaner, and LexRank sentence ranker.
  - One-click **Join Meeting** extraction for Google Meet, Zoom, Microsoft Teams, and Webex links.
- **Modern Interactive UI**:
  - Built with **React 19, TypeScript, and Vite**, featuring dynamic `[[CHOICES]]` follow-up pills, batch **Mark as read** sync (`gmail.modify`), light/dark/system themes, and copy/retry controls.

---

## Architecture & Flow

```mermaid
flowchart TD
    User([User / Browser]) <--> ReactUI[React 19 UI]
    ReactUI <--> FastAPI[FastAPI Backend /agent/chat]

    FastAPI --> ConvLoad[Postgres Conversations, Affinity & Semantic Memory]
    ConvLoad --> DeltaSync[Label-Only Gmail History Delta Sync]
    DeltaSync --> CacheCheck{Postgres response_cache<br/>matching mailbox_version?}

    CacheCheck -- Hit --> FinalResp[Cached Response + Follow-up Choices]
    CacheCheck -- Miss --> PromptGen[Adaptive System Prompt<br/>Local Timezone + Memory + Context]

    PromptGen --> LLM[Single Configured LLM<br/>Gemini 3.1 Flash Lite / Groq]
    LLM <--> ToolLoop{Tool Call?}
    ToolLoop -- Yes --> Tools[EmailAgentTools<br/>Hybrid pgvector Index + Gmail API]
    Tools --> LLM
    ToolLoop -- No --> Persist[Save Conversation Turn, Cache & Async Memory]

    Persist --> FinalResp
    FinalResp --> ReactUI
```

---

## Project Structure

```text
bridgeai-email-agent/
├── app/
│   ├── api/routes/            # FastAPI routes (agent, auth, sync, health)
│   ├── core/                  # Config, Postgres pool/HNSW, FastEmbed, crypto, logger, session
│   ├── integrations/          # Gmail REST provider & Google OAuth 2.0 manager
│   ├── prompts/               # Adaptive agent system prompt & email analysis prompt
│   ├── schemas/               # Pydantic request/response models & shared LLM dataclasses
│   ├── services/              # Chat orchestrator, Gemini/Groq clients, tools, index, ranker, sync
│   └── static/react-ui/       # Compiled React production assets served by FastAPI
├── docs/
│   ├── ARCHITECTURE.md        # Architecture & request-flow overview
│   └── SETUP.md               # Windows / macOS / Linux local setup guide
├── frontend/                  # React 19 + TypeScript + Vite source
│   ├── src/components/        # BrandLogo, Navbar, ChatComposer, EmailActionToolbar, EmailCard, SettingsMenu
│   └── package.json
├── tests/                     # Automated pytest suite (agent, api, integration, unit)
├── .env.example               # Environment configuration template
├── MANIFEST.in                # Source packaging manifest
├── pyproject.toml             # Package metadata & pytest configuration
├── requirements.txt           # Python runtime dependencies
├── run.py                     # Local Uvicorn entry point
└── vercel.json                # Vercel deployment & daily cron configuration
```

---

## Getting Started Locally

See [docs/SETUP.md](docs/SETUP.md) for full Windows and macOS/Linux instructions.

### Quick Start

1. **Create a virtual environment & install dependencies**
   ```bash
   python -m venv .venv
   # Windows: .venv\Scripts\activate
   # macOS/Linux: source .venv/bin/activate
   pip install -r requirements.txt
   ```
2. **Configure environment (`.env`)**
   ```bash
   cp .env.example .env
   ```
   Set `GEMINI_API_KEY` (or set `LLM_PROVIDER=groq` + `GROQ_API_KEY`) and optionally `DATABASE_URL` (Neon PostgreSQL + `pgvector`) and `TOKEN_ENCRYPTION_KEY`.
   Place your Google Cloud OAuth **Desktop app** JSON at `credentials/credentials.json` (or configure `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, and `GOOGLE_REDIRECT_URI` for web OAuth).
3. **Run the server**
   ```bash
   python run.py
   ```
   Open `http://127.0.0.1:8000` in your browser.

---

## Running Automated Tests

```bash
pytest -q
```

---

## License

This project is open source under the MIT License.
