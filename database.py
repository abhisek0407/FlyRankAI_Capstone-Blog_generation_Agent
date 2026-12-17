from __future__ import annotations

import os
from functools import lru_cache

from pymongo import MongoClient


@lru_cache(maxsize=1)
def get_client() -> MongoClient:
    uri = os.getenv("MONGODB_URI")
    if not uri:
        raise RuntimeError("MONGODB_URI is missing. Copy .env.example to .env and configure Atlas.")
    client = MongoClient(uri, serverSelectionTimeoutMS=5000, connectTimeoutMS=5000)
    client.admin.command("ping")
    return client


def get_database():
    name = os.getenv("MONGODB_DATABASE", "flyrank_blog_agent")
    database = get_client()[name]
    database.blogs.create_index([("owner_id", 1), ("created_at", -1)])
    database.users.create_index("email", unique=True)
    return database
