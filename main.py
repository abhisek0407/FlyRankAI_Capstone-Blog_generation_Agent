from __future__ import annotations

from datetime import datetime, timezone

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, status
from pydantic import BaseModel, Field
from pymongo.errors import PyMongoError

from database import get_database

load_dotenv()

app = FastAPI(title="Blog Agent Capstone", version="0.2.0")


class CreateBlogRequest(BaseModel):
    topic: str = Field(min_length=3, max_length=300, examples=["How vector databases work"])


class BlogResponse(BaseModel):
    id: str
    topic: str
    title: str
    markdown: str
    created_at: datetime


def create_draft(topic: str) -> dict[str, str]:
    """Deterministic placeholder logic for the M2 end-to-end skeleton."""
    clean_topic = " ".join(topic.split())
    title = f"A short introduction to {clean_topic}"
    markdown = (
        f"# {title}\n\n"
        f"This is the M2 walking-skeleton draft for **{clean_topic}**.\n\n"
        "The request passed API validation, reached the blog logic, and is saved to MongoDB."
    )
    return {"title": title, "markdown": markdown}


@app.post("/blogs", response_model=BlogResponse, status_code=status.HTTP_201_CREATED)
def create_blog(request: CreateBlogRequest) -> BlogResponse:
    """Create a draft, persist it, fetch it back, and return that saved record."""
    try:
        database = get_database()
        draft = create_draft(request.topic)
        document = {
            "topic": request.topic.strip(),
            **draft,
            "created_at": datetime.now(timezone.utc),
        }
        inserted = database.blogs.insert_one(document)
        saved = database.blogs.find_one({"_id": inserted.inserted_id})
        if saved is None:
            raise HTTPException(status_code=500, detail="Blog was saved but could not be read back")
        return BlogResponse(
            id=str(saved["_id"]),
            topic=saved["topic"],
            title=saved["title"],
            markdown=saved["markdown"],
            created_at=saved["created_at"],
        )
    except HTTPException:
        raise
    except (RuntimeError, PyMongoError) as exc:
        raise HTTPException(status_code=503, detail=f"MongoDB is unavailable: {type(exc).__name__}") from exc
