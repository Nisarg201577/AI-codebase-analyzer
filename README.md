# AI-Assisted React Codebase Analyzer

Upload a zipped React project (JSX/JS/CSS) and get a report of CSS class-name
conflicts and related issues. Detection uses deterministic static analysis.
An LLM, **Groq (`openai/gpt-oss-120b`) by default**, explains each issue,
answers follow-up questions and suggests class names for auto-fixes.

**Scope:** React projects with `.jsx`, `.js` and `.css` files (including CSS
Modules). TypeScript and other languages are not supported.

---

## How it works

```
React ZIP
  → Project scanner        (finds .jsx/.js/.css, skips node_modules etc.)
  → CSS parser             (tinycss2)
  → JSX parser             (Babel, through a small Node helper)
  → Relationship model     (CSS definitions ↔ JSX usages ↔ imports)
  → App boundaries and import graph   (which app can reach which CSS file)
  → Issue detection        (deterministic rules, no LLM)
  → LLM (Groq)             (explanations and chat, on demand)
     + optional RAG        (ChromaDB with Ollama embeddings)
  → React dashboard
```

## Issue types

| Type | Meaning | Severity |
|---|---|---|
| `css_conflict` | Same class in 2+ files, confirmed reachable from the same app, with disagreeing properties | High |
| `partial_overlap_class` | Conflicting properties, but not fully confirmed or only partly disagreeing | Medium or Low |
| `duplicate_class` | Same class in 2+ files, properties agree or don't overlap | Low |
| `undefined_css_class` | Used in JSX, no matching CSS rule | Medium |
| `unused_css_class` | Defined in CSS, never used as a static className | Medium, or Low if the project uses dynamic classNames |
| `unimported_css_file` | CSS file never imported | Low |
| `tailwind_utility_conflict` | Utilities on the same element and variant setting one property differently, e.g. `p-4 p-2` | Medium |

Classes with the same name that are shown **not** to interact are reported
separately as isolated duplicates.

Low-severity issues are left out of the main list by default. Add
`?include_low=true` to `/api/scan` to include them.

In CSS Modules, locally scoped classes are excluded from cross-file conflict
checks. `:global(...)` classes are checked like normal classes.

---

## Tech stack

- **Backend:** Python, FastAPI, tinycss2, SQLite, ChromaDB
- **JSX parsing:** Node.js with Babel
- **Frontend:** React 19, Vite
- **LLM:** Groq API (any OpenAI-compatible provider also works)

## Project structure

```
backend/
  app/               API, scanning, parsing, analysis, fixing, LLM code
  js_helper/         Babel parser called from Python
  sample_project/    small test fixture
  sample_multiapp_project/   multi-app test fixture
  test_*.py          standalone test scripts
  requirements.txt
frontend/
  src/               landing, login, upload and results screens
```

---

## Setup

### Requirements
- Python 3.11 or newer
- Node.js 20.19+ or 22.12+
- A Groq API key from https://console.groq.com

### Backend
```
cd backend
python -m venv venv
venv\Scripts\activate          # Windows
# source venv/bin/activate     # Mac/Linux

pip install -r requirements.txt

cd js_helper
npm install
cd ..
```

Create `backend/.env`:
```
LLM_API_KEY=your_groq_api_key
```

`.env` is listed in `.gitignore`. Never commit your key.

### Frontend
```
cd frontend
npm install
```

---

## Running

**Terminal 1, backend** (from `backend/`, with the venv active):
```
uvicorn app.main:app --reload
```
API: http://127.0.0.1:8000 (interactive docs at `/docs`)

**Terminal 2, frontend** (from `frontend/`):
```
npm run dev
```
Open http://localhost:5173

The frontend's backend address is set in `frontend/src/api/analysisApi.js`
(`API_BASE_URL`, default `http://127.0.0.1:8000`).

### Optional: Ollama for RAG
Ollama is **not needed** for explanations or chat. It only supplies embeddings
for extra retrieved context. Without it, that step is skipped.

```
ollama pull nomic-embed-text
```

---

## Using it

1. Zip a React project (or `backend/sample_project`).
2. Open the app, then sign up, log in or continue as guest.
3. Upload the zip and click **Analyze Project**.
4. Select an issue. Its AI explanation is generated automatically.
5. Ask follow-up questions in the chat panel. It also understands commands
   such as "Generate a fix", "Validate the fix" and "Fix it".
6. Fix one issue or all fixable issues, then download the fixed project as a zip.

---

## Auto-fixing

Available for `css_conflict`, `partial_overlap_class` and `duplicate_class`.

- Fixes are planned and patched by deterministic code.
- Each fix is validated in a sandbox copy by running the analyzer again, with
  up to 3 attempts.
- The LLM only suggests replacement class names, which are checked before use.
- Your original upload is not edited. Fixes are delivered in a downloaded zip.

Review the changes before using them.

---

## Configuration

Set these in `backend/.env`. All except `LLM_API_KEY` have defaults.

| Variable | Default |
|---|---|
| `LLM_PROVIDER` | `groq` |
| `LLM_MODEL` | `openai/gpt-oss-120b` |
| `LLM_API_KEY` | empty |
| `LLM_BASE_URL` | `https://api.groq.com/openai/v1` |
| `LLM_MAX_REQUESTS_PER_MINUTE` | `28` |
| `LLM_MAX_TOKENS_PER_MINUTE` | `8000` |
| `LLM_MAX_RETRIES` | `3` |
| `OLLAMA_BASE_URL` | `http://localhost:11434` |
| `OLLAMA_EMBED_MODEL` | `nomic-embed-text` |
| `CORS_ALLOWED_ORIGINS` | localhost:5173 and the project's Vercel URLs |
| `MAX_UPLOAD_SIZE_MB` | `50` |
| `MAX_UNCOMPRESSED_SIZE_MB` | `500` |
| `RATE_LIMIT_SCAN_PER_MINUTE` | `10` |
| `RATE_LIMIT_LLM_PER_MINUTE` | `20` |

---

## API endpoints

| Endpoint | Method | Purpose |
|---|---|---|
| `/` | GET | Health check |
| `/api/scan` | POST | Upload a zip and get issues (no LLM calls) |
| `/api/explain/{job_id}/{issue_id}` | POST | Explain one issue |
| `/api/chat/{job_id}/{issue_id}` | POST | Chat about one issue: `{"message": "..."}` |
| `/api/plan-fix/{job_id}/{issue_id}` | POST | Plan a fix |
| `/api/generate-patch/{job_id}/{issue_id}` | POST | Generate a patch |
| `/api/validate-patch/{job_id}/{issue_id}` | POST | Validate a patch |
| `/api/fix/{job_id}/{issue_id}` | POST | Plan, patch and validate |
| `/api/fix/{job_id}/{issue_id}/download` | POST | Download with one fix applied |
| `/api/fix-all/{job_id}` | POST | Run all fixes and wait for the result |
| `/api/fix-all/{job_id}/start` | POST | Run all fixes in the background |
| `/api/fix-all/{job_id}/progress` | GET | Bulk fix progress |
| `/api/fix-all/{job_id}/download` | POST | Download with all validated fixes applied |

Scan results are saved in SQLite (`backend/analyzer.db`) and survive a backend
restart. AI explanations, chat history and fix results are kept in memory only.

---

## Testing

Run test scripts from `backend/` with the venv active, for example:
```
python test_scanner.py
python test_css_parser.py
python test_jsx_parser.py
python test_issue_detector.py
python test_scope_aware_conflicts.py
python test_fix_patch.py
python test_persistence.py
python test_api_security.py
```

---

## Known limitations

- **Login is a demo only.** Accounts, including passwords in plain text, are
  stored in the browser's localStorage. The API itself has no authentication.
  Don't reuse a real password.
- **Data leaves your machine.** Explanations, chat and rename suggestions send
  details about your code to the configured LLM provider.
- **Rate limits** are per process and in memory. Groq's free tier can make bulk
  fixes slow.
- **RAG** currently works only for the first project analyzed after the backend
  starts, because the ChromaDB collection name is reused.
- **CSS selectors:** conflict analysis covers simple class selectors and
  `:global(...)`. Descendant selectors, IDs, tags and pseudo-classes are not
  analyzed.
- **Dynamic classNames** are extracted on a best-effort basis.
- **Tailwind** checks cover a limited set of utility families.
- **Not supported:** styled-components, TypeScript, SCSS module nesting.