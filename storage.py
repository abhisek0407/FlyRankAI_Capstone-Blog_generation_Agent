from __future__ import annotations

from typing import Any

from bson import ObjectId
from datetime import datetime, timezone
from database import get_database


def db():
    return get_database()


def serialize(document: dict[str, Any]) -> dict[str, Any]:
    result = dict(document)
    result["id"] = str(result.pop("_id"))
    for key, value in list(result.items()):
        if isinstance(value, datetime):
            result[key] = value.isoformat()
    return result


def save_blog(owner_id: str, topic: str, markdown: str, title: str = "", plan: Any = None,
              evidence: Any = None, image_specs: Any = None) -> str:
    document = {
        "owner_id": owner_id,
        "topic": topic.strip(),
        "title": title.strip() or topic.strip(),
        "markdown": markdown,
        "plan": plan,
        "evidence": evidence or [],
        "image_specs": image_specs or [],
        "created_at": datetime.now(timezone.utc),
    }
    return str(db().blogs.insert_one(document).inserted_id)


def list_blogs(owner_id: str, limit: int = 50) -> list[dict[str, Any]]:
    return [serialize(item) for item in db().blogs.find(
        {"owner_id": owner_id}, {"markdown": 0}
    ).sort("created_at", -1).limit(limit)]


def get_blog(owner_id: str, blog_id: str) -> dict[str, Any] | None:
    if not ObjectId.is_valid(blog_id):
        return None
    document = db().blogs.find_one({"_id": ObjectId(blog_id), "owner_id": owner_id})
    return serialize(document) if document else None


def log_llm_event(owner_id: str, blog_id: str | None, model: str, duration_ms: int,
                  status: str, token_usage: dict[str, int] | None, cost_usd: float | None) -> None:
    db().llm_logs.insert_one({
        "owner_id": owner_id,
        "blog_id": blog_id,
        "model": model,
        "duration_ms": duration_ms,
        "status": status,
        "token_usage": token_usage,
        "cost_usd": cost_usd,
        "created_at": datetime.now(timezone.utc),
    })


def list_llm_logs(owner_id: str, limit: int = 50) -> list[dict[str, Any]]:
    return [serialize(item) for item in db().llm_logs.find(
        {"owner_id": owner_id}
    ).sort("created_at", -1).limit(limit)]
