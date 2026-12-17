from __future__ import annotations

from datetime import datetime, timezone

import jwt
from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, EmailStr, Field
from pymongo.errors import DuplicateKeyError, PyMongoError

from database import get_database
from security import create_access_token, decode_access_token, hash_password, verify_password

load_dotenv()

app = FastAPI(title="Blog Agent Capstone", version="0.3.0")
bearer = HTTPBearer(auto_error=False)


class Credentials(BaseModel):
    email: EmailStr
    password: str = Field(min_length=10, max_length=72)


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"


class CreateBlogRequest(BaseModel):
    topic: str = Field(min_length=3, max_length=300, examples=["How vector databases work"])


class BlogResponse(BaseModel):
    id: str
    topic: str
    title: str
    markdown: str
    created_at: datetime


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
) -> dict:
    if credentials is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Bearer token required",
            headers={"WWW-Authenticate": "Bearer"},
        )
    try:
        claims = decode_access_token(credentials.credentials)
        user_id = claims.get("sub")
        if not user_id:
            raise ValueError("JWT subject is missing")
        return {"id": user_id, "email": claims.get("email", "")}
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired access token",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc


def create_draft(topic: str) -> dict[str, str]:
    """Deterministic placeholder logic for the M2 walking skeleton."""
    clean_topic = " ".join(topic.split())
    title = f"A short introduction to {clean_topic}"
    markdown = (
        f"# {title}\n\n"
        f"This is the M2 walking-skeleton draft for **{clean_topic}**.\n\n"
        "The authenticated request passed API validation, reached the blog logic, and is saved to MongoDB."
    )
    return {"title": title, "markdown": markdown}


@app.post("/auth/register", response_model=TokenResponse, status_code=status.HTTP_201_CREATED)
def register(credentials: Credentials) -> TokenResponse:
    try:
        database = get_database()
        normalized_email = str(credentials.email).lower()
        result = database.users.insert_one(
            {
                "email": normalized_email,
                "password_hash": hash_password(credentials.password),
                "created_at": datetime.now(timezone.utc),
            }
        )
        token = create_access_token(str(result.inserted_id), normalized_email)
        return TokenResponse(access_token=token)
    except DuplicateKeyError as exc:
        raise HTTPException(status_code=409, detail="An account with this email already exists") from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except PyMongoError as exc:
        raise HTTPException(status_code=503, detail="MongoDB is unavailable") from exc


@app.post("/auth/login", response_model=TokenResponse)
def login(credentials: Credentials) -> TokenResponse:
    try:
        database = get_database()
        normalized_email = str(credentials.email).lower()
        user = database.users.find_one({"email": normalized_email})
        if user is None or not verify_password(credentials.password, user["password_hash"]):
            raise HTTPException(status_code=401, detail="Invalid email or password")
        token = create_access_token(str(user["_id"]), user["email"])
        return TokenResponse(access_token=token)
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except PyMongoError as exc:
        raise HTTPException(status_code=503, detail="MongoDB is unavailable") from exc


@app.post("/blogs", response_model=BlogResponse, status_code=status.HTTP_201_CREATED)
def create_blog(
    request: CreateBlogRequest,
    user: dict = Depends(get_current_user),
) -> BlogResponse:
    """Require a valid JWT, save the draft for that user, then return the saved record."""
    try:
        database = get_database()
        draft = create_draft(request.topic)
        document = {
            "owner_id": user["id"],
            "topic": request.topic.strip(),
            **draft,
            "created_at": datetime.now(timezone.utc),
        }
        inserted = database.blogs.insert_one(document)
        saved = database.blogs.find_one({"_id": inserted.inserted_id, "owner_id": user["id"]})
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
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except PyMongoError as exc:
        raise HTTPException(status_code=503, detail="MongoDB is unavailable") from exc
