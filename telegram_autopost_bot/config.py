from __future__ import annotations

import os
from dataclasses import dataclass
from dotenv import load_dotenv

load_dotenv()


@dataclass(frozen=True)
class Settings:
    bot_token: str
    api_id: int
    api_hash: str
    developer_ids: frozenset[int]
    db_path: str
    sessions_dir: str
    webapp_url: str
    webapp_host: str
    webapp_port: int


def load_settings() -> Settings:
    bot_token = os.getenv("BOT_TOKEN", "").strip()
    raw_api_id = os.getenv("API_ID", "").strip()
    api_hash = os.getenv("API_HASH", "").strip()
    raw_devs = os.getenv("DEVELOPER_IDS", "").strip()
    db_path = os.getenv("DB_PATH", "bot_data.db").strip()
    sessions_dir = os.getenv("SESSIONS_DIR", "temp_sessions").strip()
    webapp_url = os.getenv("WEBAPP_URL", "").strip()
    webapp_host = os.getenv("WEBAPP_HOST", "0.0.0.0").strip()
    webapp_port = int(os.getenv("WEBAPP_PORT", "8080").strip() or "8080")

    if not bot_token or not raw_api_id or not api_hash:
        raise RuntimeError(
            "Missing required environment variables: BOT_TOKEN, API_ID, API_HASH."
        )

    dev_ids: set[int] = set()
    for part in raw_devs.split(","):
        part = part.strip()
        if part.isdigit():
            dev_ids.add(int(part))

    os.makedirs(sessions_dir, exist_ok=True)
    return Settings(
        bot_token=bot_token,
        api_id=int(raw_api_id),
        api_hash=api_hash,
        developer_ids=frozenset(dev_ids),
        db_path=db_path,
        sessions_dir=sessions_dir,
        webapp_url=webapp_url,
        webapp_host=webapp_host,
        webapp_port=webapp_port,
    )


settings = load_settings()
