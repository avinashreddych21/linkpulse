import os
os.environ.setdefault("ZYNLOLINK_DB", "/tmp/zynlolink.db")
from app.main import app  # noqa: F401  (Vercel Python entrypoint)
