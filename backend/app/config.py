"""
Central place for constants used across the backend.
Keeping these here (instead of scattered in each file) means when you
later want to support .ts/.tsx or change ignored folders, you change one file.
"""
import os
from dotenv import load_dotenv

# Root of the backend project (the "backend/" folder itself) — computed
# BEFORE load_dotenv() so the .env lookup itself is portable, unlike a
# hardcoded absolute path (which only works on the machine/folder location
# it was written for).
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
load_dotenv(os.path.join(BASE_DIR, ".env"))  # Load environment variables from .env file if present

# Where extracted/uploaded projects live during analysis
WORKSPACE_DIR = os.path.join(BASE_DIR, "workspace")

# SQLite database persisting scan results across backend restarts (see
# db.py). A file path, not a connection string — swapping to Postgres
# later means replacing db.py's connection logic, not this constant or
# job_cache.py's public save_job()/get_job() API.
DB_PATH = os.path.join(BASE_DIR, "analyzer.db")

# MVP scope: React projects only. No .ts/.tsx/.py/.java etc.
ALLOWED_EXTENSIONS = {".jsx", ".js", ".css"}

# Folders we never want to scan into — huge, irrelevant, or noisy
IGNORED_DIRS = {
    "node_modules",
    ".git",
    "dist",
    "build",
    ".next",
    "coverage",
    "__pycache__",
    ".vscode",
    ".idea",
}

# Make sure the workspace folder exists as soon as the app starts
os.makedirs(WORKSPACE_DIR, exist_ok=True)

# ---- LLM settings (Phase 5+) ----
# Provider-agnostic: works with any OpenAI-compatible chat completions API
# (Groq, OpenAI itself, Together, Fireworks, a local Ollama's /v1 endpoint,
# etc.) since they all speak the same request/response shape at
# POST {LLM_BASE_URL}/chat/completions.
LLM_PROVIDER = os.getenv("LLM_PROVIDER", "groq")
LLM_MODEL = os.getenv("LLM_MODEL", "openai/gpt-oss-120b")
LLM_API_KEY = os.getenv("LLM_API_KEY", "")
LLM_BASE_URL = os.getenv("LLM_BASE_URL", "https://api.groq.com/openai/v1")

# Embeddings (used only for the optional RAG retrieval layer in
# vector_store.py) still default to a local Ollama instance, since Groq
# and most fast-inference providers don't serve an embeddings endpoint.
# This is OPTIONAL — if unreachable, main.py already catches the failure
# and RAG retrieval is silently skipped; explanations/chat still work off
# the Phase 4 structured context alone, just without the extra loosely-
# related retrieved chunks. Point OLLAMA_BASE_URL elsewhere (or leave
# Ollama uninstalled) and nothing breaks.
OLLAMA_BASE_URL = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")
OLLAMA_EMBED_MODEL = os.getenv("OLLAMA_EMBED_MODEL", "nomic-embed-text")
# ---- API security (Phase D slice 2) ----
# Comma-separated list of allowed frontend origins, e.g.
# "http://localhost:5173,https://myapp.example.com". Defaults to the
# Vite dev server's usual ports so local dev keeps working unmodified —
# but this is a real allowlist now, not "*". Override via env var before
# deploying anywhere other than localhost.
CORS_ALLOWED_ORIGINS = [
    o.strip().rstrip("/")
    for o in os.getenv(
        "CORS_ALLOWED_ORIGINS",
        "https://ai-codebase-analyzer-sandy.vercel.app,"
        "https://ai-codebase-analyzer-4iz2lpnt6-23bt04172-6828s-projects.vercel.app,"
        "http://localhost:5173,"
        "http://127.0.0.1:5173"
    ).split(",")
    if o.strip()
]

# Reject uploads bigger than this before they're even fully written to
# disk (see main.py's streamed size check) — protects against someone
# uploading a multi-GB file and exhausting disk/memory.
MAX_UPLOAD_SIZE_MB = int(os.getenv("MAX_UPLOAD_SIZE_MB", "50"))

# Reject a zip whose TOTAL uncompressed content would exceed this, checked
# from the zip's own directory listing BEFORE extracting anything — the
# classic "zip bomb" defense (a tiny compressed file that decompresses to
# gigabytes). See zip_handler.py.
MAX_UNCOMPRESSED_SIZE_MB = int(os.getenv("MAX_UNCOMPRESSED_SIZE_MB", "500"))

# Simple in-memory per-IP rate limiting (see rate_limit.py) — good enough
# for a single-process dev/small-deployment setup; the same multi-worker
# caveat as job_cache.py's in-memory dict applies (state isn't shared
# across worker processes). Two tiers: a looser one for /api/scan (cheap,
# local, no LLM call), a tighter one for anything that calls an LLM
# (explain/chat/fix) since those cost real money per request.
RATE_LIMIT_SCAN_PER_MINUTE = int(os.getenv("RATE_LIMIT_SCAN_PER_MINUTE", "10"))
RATE_LIMIT_LLM_PER_MINUTE = int(os.getenv("RATE_LIMIT_LLM_PER_MINUTE", "20"))

# ---- Outbound LLM provider pacing (see llm_client.py) ----
# RATE_LIMIT_LLM_PER_MINUTE above throttles INCOMING requests to our own
# API's LLM-calling endpoints. It does nothing to pace the OUTBOUND calls
# a single one of those endpoints can fan out into internally — /api/fix-
# all plans/patches/validates every issue in a job, and every
# rename_scoped_class issue costs one outbound call to the LLM provider.
# A project with a few hundred such issues can burst far more than 20
# outbound calls in a minute even though it was only ever ONE inbound
# request, which is what trips the PROVIDER's own per-minute limit (Groq
# free tier is commonly 30/min for some models) and comes back as HTTP
# 429. Set this to whatever your actual provider/plan allows; the default
# is deliberately conservative.
LLM_MAX_REQUESTS_PER_MINUTE = int(os.getenv("LLM_MAX_REQUESTS_PER_MINUTE", "28"))

# The tighter of the two ceilings in practice. Groq's free tier for the
# default model here (openai/gpt-oss-120b) is 30 requests/minute AND
# separately 8,000 TOKENS/minute (confirmed against
# https://console.groq.com/docs/rate-limits) — the token ceiling binds
# first on almost every call, since a single explain/chat call's prompt
# (structured issue context + retrieved RAG chunks) can run several
# hundred tokens on its own. Pacing by request count alone (above) was
# not enough; this estimates prompt+completion tokens per call and paces
# THAT against a trailing 60s window too. If you're on a different
# provider/plan, check its actual TPM limit and set this to match — a
# too-high value here just means you'll still see 429s; a too-low value
# only costs you some throughput, never correctness.
LLM_MAX_TOKENS_PER_MINUTE = int(os.getenv("LLM_MAX_TOKENS_PER_MINUTE", "8000"))

# How many times to retry a single outbound LLM call after a 429 (rate
# limited) or 5xx (transient server error) response, honoring the
# provider's Retry-After header when present, before giving up and
# falling back to llm_client.py's soft-failure message for that call.
LLM_MAX_RETRIES = int(os.getenv("LLM_MAX_RETRIES", "3"))