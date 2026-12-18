"""Small utility used for local debugging; the Compose healthcheck handles normal startup."""
import os
import time

from sqlalchemy import create_engine, text

url = os.getenv("DATABASE_URL", "postgresql+psycopg://agentoodle:agentoodle@localhost:5432/agentoodle")
engine = create_engine(url, pool_pre_ping=True)
for attempt in range(30):
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        print("PostgreSQL is ready")
        break
    except Exception:
        time.sleep(2)
else:
    raise SystemExit("PostgreSQL did not become ready")
