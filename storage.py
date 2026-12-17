from __future__ import annotations

from typing import Any

from bson import ObjectId
from datetime import datetime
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
        "created_at": datetime.now().astimezone(),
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
