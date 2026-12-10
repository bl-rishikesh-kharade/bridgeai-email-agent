# BridgeAI Email Agent Setup

BridgeAI runs locally or on serverless web hosting (Vercel) and connects securely to Gmail via Google OAuth 2.0. You provide your AI API key (`GEMINI_API_KEY` by default, or `GROQ_API_KEY` if `LLM_PROVIDER=groq`) and an optional Neon PostgreSQL (`DATABASE_URL`) instance for persistent conversations, response caching, adaptive learning, and hybrid `pgvector` search.

## Before You Start

- Python 3.12 or newer
- A Gemini API key from [Google AI Studio](https://aistudio.google.com/) (or a Groq API key)
- A Google Cloud OAuth **Desktop app** (local) or **Web application** (deployed) client with the **Gmail API** enabled
- Optional (recommended): A [Neon](https://neon.tech/) PostgreSQL database with `pgvector`

## Windows

1. Install Python 3.12 or newer and enable **Add Python to PATH**.
2. Open PowerShell in the `bridgeai-email-agent` folder and create the virtual environment:

   ```powershell
   py -3.12 -m venv .venv
   .\.venv\Scripts\Activate.ps1
   python -m pip install --upgrade pip
   python -m pip install -r requirements.txt
   ```

3. In Google Cloud Console, enable **Gmail API**, configure the OAuth consent screen, and create a **Desktop app** OAuth client (download its JSON) or a **Web application** client (`GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `GOOGLE_REDIRECT_URI`). If your OAuth app is in Testing, add your Google account as a test user.
4. Create your local config and credentials folder:

   ```powershell
   Copy-Item .env.example .env
   New-Item -ItemType Directory -Force credentials
   ```

5. Place your downloaded OAuth JSON at `credentials\credentials.json`. Edit `.env` to set `GEMINI_API_KEY` and optionally `DATABASE_URL` and `TOKEN_ENCRYPTION_KEY`. Keep `.env`, `credentials/`, and `token.json` private — they are excluded by `.gitignore`.
6. Start the app:

   ```powershell
   python run.py
   ```

7. Open `http://127.0.0.1:8000`, click **Continue with Google**, authorize access, and start chatting.

## macOS / Linux

1. Open Terminal in `bridgeai-email-agent` and create the virtual environment:

   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   python -m pip install --upgrade pip
   python -m pip install -r requirements.txt
   ```

2. Create local configuration and credentials folders:

   ```bash
   cp .env.example .env
   mkdir -p credentials
   ```

3. Place your OAuth JSON at `credentials/credentials.json`, configure `.env` (`GEMINI_API_KEY`, optional `DATABASE_URL` / `TOKEN_ENCRYPTION_KEY`), and run:

   ```bash
   python run.py
   ```

4. Open `http://127.0.0.1:8000` in your browser.

## Rebuilding the Frontend (Optional)

FastAPI serves prebuilt assets from `app/static/react-ui/` (or `frontend/dist/` when present). To rebuild after editing `frontend/src/`:

```bash
cd frontend
npm install
npm run build
```

Then copy `frontend/dist/` into `app/static/react-ui/` so packaged/deployed builds include the latest UI.

## Using the Workspace

- **Unread important**: Ranks unread mail by human relevance, user mentions, starred labels, and learned sender/topic affinity (not bulk promotions).
- **Natural Chat & Follow-up Pills**: Ask about senders, topics, spam, sent mail, or open individual emails. Conversations persist across page reloads in PostgreSQL when `DATABASE_URL` is configured.
- **Mark as Read & Meeting Links**: Select email cards to mark them read directly in Gmail and sync the index immediately, or launch detected Google Meet / Zoom / Teams links in one click.

To disconnect or switch Google accounts, click **Switch account** in the Settings menu (or stop the app and delete local `token.json`).
