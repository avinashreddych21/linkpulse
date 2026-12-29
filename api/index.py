import os
os.environ.setdefault("LINKPULSE_DB", "/tmp/linkpulse.db")
from app.main import app  # noqa: F401  (Vercel Python entrypoint)
