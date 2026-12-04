import os

# Minimal settings so app modules import without a real .env.
os.environ.setdefault("DATABASE_URL", "postgresql://u:p@localhost:5432/test")
os.environ.setdefault("JINA_API_KEY", "test")
os.environ.setdefault("GEMINI_API_KEY", "test")
