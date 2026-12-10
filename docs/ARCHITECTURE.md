# BridgeAI Email Agent Architecture

## Startup

```text
python run.py
  → app/main.py creates GoogleOAuthManager, GmailEmailProvider, and ChatService
  → FastAPI lifespan starts the local background sync worker (when DATABASE_URL is configured)
  → FastAPI registers health, auth, agent, and sync routes
  → FastAPI serves the built React interface (frontend/dist or app/static/react-ui)
```

## Connect Google

```text
Continue with Google button
  → POST /auth/connect
  → Web mode (GOOGLE_CLIENT_ID set): redirects through /auth/login → Google OAuth 2.0 PKCE → /auth/callback
  → Local mode: Desktop OAuth flow saves credentials to token.json
  → Encrypted credentials are stored for background sync (when TOKEN_ENCRYPTION_KEY & DATABASE_URL are set)
  → UI loads the email workspace and triggers /api/sync/now
```

## Chat Request & Mailbox Intelligence Flow

```text
User message
  → React sends POST /agent/chat (with conversation_id, context_email_ids, timezone)
  → app/api/routes/agent.py resolves the authenticated session & Gmail provider
  → app/services/chat_service.py:
      1. Loads Postgres conversation state, sender affinity, top engaged senders & semantic memories
      2. Runs lightweight label-only Gmail history delta sync (sync_label_delta)
      3. Checks Postgres response_cache scoped by mailbox_version
      4. Sends conversation + system prompt + tool declarations to the single configured LLM
         (GeminiService with gemini-3.1-flash-lite, or GroqService when LLM_PROVIDER=groq)
      5. Executes validated read-only / index tools via app/services/email_tools.py (max 5 calls)
      6. Persists conversation turn + active_state and updates response_cache & memories
  → Structured response, dynamic [[CHOICES]], and ranked email cards return to React
```

- **Priority & Adaptive Ranking (`app/services/email_ranker.py`)**: Evaluates unread and search candidates using human-vs-automated heuristics, sender affinity, starred status, and learned topic exemplars without fixed keyword lists or trusting Gmail's `IMPORTANT` label on promotions.
- **Hybrid Index & Vector Search (`app/services/email_index_service.py`)**: Combines PostgreSQL lexical/whole-word regex search with `pgvector` HNSW cosine similarity over 384-dim local FastEmbed (`BAAI/bge-small-en-v1.5`) vectors and automated on-demand catchup.
- **Mark as Read (`POST /agent/emails/mark-read`)**: Uses the `gmail.modify` scope to mark user-selected emails as read in Gmail and immediately syncs `email_index` + invalidates cached responses. No delete or send actions exist.

## Main Files

| File or Folder | Responsibility |
|---|---|
| `run.py` | Entry point starting the Uvicorn server (`app.main:run`). |
| `app/main.py` | Application factory, service wiring, lifespan sync loop, static UI serving. |
| `app/api/routes/auth.py` | Google OAuth PKCE / desktop connect, status, and disconnect endpoints. |
| `app/api/routes/agent.py` | Chat, conversation reload, mark-as-read, and memory clear endpoints. |
| `app/api/routes/sync.py` | Background cron sync, manual sync trigger, and sync status endpoints. |
| `app/api/routes/health.py` | Health check endpoint (`GET /health`). |
| `app/services/chat_service.py` | Conversational orchestration, cache lookup/save, tool loop, choice parsing. |
| `app/services/gemini_service.py` | Single-model Google GenAI SDK integration (`gemini-3.1-flash-lite`). |
| `app/services/groq_service.py` | Single-model Groq OpenAI-compatible client (`openai/gpt-oss-120b`). |
| `app/services/email_tools.py` | Tool schemas, argument validation, Gmail/index execution, engagement tracking. |
| `app/services/email_index_service.py` | Sync state, incremental label/history delta sync, smart ingest, pgvector search. |
| `app/services/email_ranker.py` | Adaptive priority evaluation and automated-cluster deduplication. |
| `app/services/email_summary.py` | Offline 4-stage HTML/CSS cleanup, LexRank summary, and meeting URL extraction. |
| `app/services/memory_service.py` | Postgres conversations, response cache, semantic memories, and sender affinity. |
| `app/services/sync_worker.py` | Local daemon sync loop and multi-account cron sync runner. |
| `app/schemas/` | Pydantic request/response schemas and shared `llm.py` dataclasses. |
| `app/core/` | Config, Postgres pool/HNSW helpers, FastEmbed embeddings, crypto, logger, session. |
| `app/integrations/` | Google OAuth manager and Gmail REST provider. |
| `frontend/src/` | React 19 + TypeScript + Vite source. |
| `app/static/react-ui/` | Compiled React assets served by FastAPI. |
