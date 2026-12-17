from __future__ import annotations

from datetime import date, datetime, timezone
from html import escape
from io import BytesIO
import os
import re
import time

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException, status
from fastapi.responses import Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, EmailStr, Field
from pymongo.errors import DuplicateKeyError, PyMongoError
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer

from database import get_database
from security import make_token, read_token, hash_password, verify_password
from storage import get_blog, list_blogs, list_llm_logs, log_llm_event, save_blog
from llm_audit import UsageAuditCallback

load_dotenv()

app = FastAPI(title="FlyRank Blog Agent Capstone", version="0.4.0")
bearer = HTTPBearer(auto_error=False)


class Credentials(BaseModel):
    email: EmailStr
    password: str = Field(min_length=10, max_length=72)


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"


class CreateBlogRequest(BaseModel):
    topic: str = Field(min_length=3, max_length=300)
    as_of: date | None = None


class BlogResponse(BaseModel):
    id: str
    topic: str
    title: str
    markdown: str
    created_at: datetime


def get_current_user(credentials: HTTPAuthorizationCredentials | None = Depends(bearer)) -> dict:
    if credentials is None:
        raise HTTPException(status_code=401, detail="Bearer token required", headers={"WWW-Authenticate": "Bearer"})
    try:
        claims = read_token(credentials.credentials)
        if not claims.get("sub"):
            raise ValueError("JWT subject is missing")
        return {"id": claims["sub"], "email": claims.get("email", "")}
    except Exception as exc:
        raise HTTPException(status_code=401, detail="Invalid or expired access token", headers={"WWW-Authenticate": "Bearer"}) from exc


@app.get("/health")
def health():
    try:
        get_database().command("ping")
        return {"status": "ok", "database": "connected"}
    except Exception as exc:
        raise HTTPException(status_code=503, detail="MongoDB is unavailable") from exc


@app.post("/auth/register", response_model=TokenResponse, status_code=status.HTTP_201_CREATED)
def register(credentials: Credentials) -> TokenResponse:
    try:
        email = str(credentials.email).lower()
        result = get_database().users.insert_one({
            "email": email,
            "password_hash": hash_password(credentials.password),
            "created_at": datetime.now(timezone.utc),
        })
        return TokenResponse(access_token=make_token(str(result.inserted_id), email))
    except DuplicateKeyError as exc:
        raise HTTPException(status_code=409, detail="An account with this email already exists") from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except PyMongoError as exc:
        raise HTTPException(status_code=503, detail="MongoDB is unavailable") from exc


@app.post("/auth/login", response_model=TokenResponse)
def login(credentials: Credentials) -> TokenResponse:
    try:
        email = str(credentials.email).lower()
        user = get_database().users.find_one({"email": email})
        if user is None or not verify_password(credentials.password, user["password_hash"]):
            raise HTTPException(status_code=401, detail="Invalid email or password")
        return TokenResponse(access_token=make_token(str(user["_id"]), email))
    except HTTPException:
        raise
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except PyMongoError as exc:
        raise HTTPException(status_code=503, detail="MongoDB is unavailable") from exc


@app.post("/blogs", response_model=BlogResponse, status_code=status.HTTP_201_CREATED)
def create_blog(request: CreateBlogRequest, user: dict = Depends(get_current_user)) -> BlogResponse:
    """Run the existing LangGraph blog workflow, persist it, fetch it back, and return it."""
    started = time.perf_counter()
    audit = UsageAuditCallback()
    blog_id = None
    run_status = "error"
    try:
        from bwa_backend_streamlit_fixed import app as graph
        result = graph.invoke({
            "topic": request.topic.strip(),
            "as_of": (request.as_of or date.today()).isoformat(),
            "recency_days": 7,
            "sections": [],
            "evidence": [],
            "queries": [],
            "image_specs": [],
            "images": [],
        }, config={"callbacks": [audit]})
        markdown = result.get("final", "")
        if not markdown.strip():
            raise HTTPException(status_code=502, detail="The blog generator returned empty content")
        plan = result.get("plan")
        plan_data = plan.model_dump() if hasattr(plan, "model_dump") else plan
        title = plan_data.get("blog_title", request.topic.strip()) if isinstance(plan_data, dict) else request.topic.strip()
        evidence = [item.model_dump() if hasattr(item, "model_dump") else item for item in result.get("evidence", [])]
        blog_id = save_blog(
            user["id"], request.topic, markdown, title, plan_data,
            evidence, result.get("image_specs", []),
        )
        saved = get_blog(user["id"], blog_id)
        if not saved:
            raise HTTPException(status_code=500, detail="Generated blog was saved but could not be fetched")
        run_status = "success"
        return BlogResponse(
            id=saved["id"], topic=saved["topic"], title=saved["title"],
            markdown=saved["markdown"], created_at=saved["created_at"],
        )
    except HTTPException:
        raise
    except (RuntimeError, PyMongoError) as exc:
        raise HTTPException(status_code=503, detail="MongoDB is unavailable") from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Blog generation failed: {type(exc).__name__}") from exc
    finally:
        try:
            token_usage, cost_usd, reported_model = audit.summary()
            log_llm_event(
                user["id"], blog_id, reported_model or os.getenv("LLM_MODEL", "openrouter/free"),
                int((time.perf_counter() - started) * 1000), run_status, token_usage, cost_usd,
            )
        except Exception:
            # Audit logging must not mask the generation/API result.
            pass


@app.get("/blogs")
def get_blogs(user: dict = Depends(get_current_user)):
    try:
        return {"items": list_blogs(user["id"])}
    except (RuntimeError, PyMongoError) as exc:
        raise HTTPException(status_code=503, detail="MongoDB is unavailable") from exc


@app.get("/usage")
def get_usage_logs(user: dict = Depends(get_current_user)):
    """Return this user's LLM token/cost audit entries."""
    try:
        return {"items": list_llm_logs(user["id"])}
    except (RuntimeError, PyMongoError) as exc:
        raise HTTPException(status_code=503, detail="MongoDB is unavailable") from exc


@app.get("/blogs/{blog_id}")
def get_blog_endpoint(blog_id: str, user: dict = Depends(get_current_user)):
    try:
        blog = get_blog(user["id"], blog_id)
    except (RuntimeError, PyMongoError) as exc:
        raise HTTPException(status_code=503, detail="MongoDB is unavailable") from exc
    if not blog:
        raise HTTPException(status_code=404, detail="Blog not found")
    return blog


@app.get("/blogs/{blog_id}/report.pdf")
def blog_pdf(blog_id: str, user: dict = Depends(get_current_user)):
    try:
        blog = get_blog(user["id"], blog_id)
    except (RuntimeError, PyMongoError) as exc:
        raise HTTPException(status_code=503, detail="MongoDB is unavailable") from exc
    if not blog:
        raise HTTPException(status_code=404, detail="Blog not found")

    buffer = BytesIO()
    styles = getSampleStyleSheet()
    document = SimpleDocTemplate(buffer, pagesize=letter, title=blog["title"])
    story = [
        Paragraph(escape(blog["title"]), styles["Title"]),
        Paragraph(f"Topic: {escape(blog['topic'])}", styles["Normal"]),
        Spacer(1, 16),
    ]
    for raw_line in blog["markdown"].splitlines():
        line = raw_line.strip()
        if not line:
            story.append(Spacer(1, 6))
            continue
        line = re.sub(r"!\[([^\]]*)\]\([^)]*\)", r"\1", line)
        line = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r"\1 (\2)", line)
        if line.startswith("### "):
            style, line = styles["Heading3"], line[4:]
        elif line.startswith("## "):
            style, line = styles["Heading2"], line[3:]
        elif line.startswith("# "):
            continue
        else:
            style = styles["BodyText"]
        story.append(Paragraph(escape(line), style))
    document.build(story)
    filename = re.sub(r"[^a-zA-Z0-9_-]+", "_", blog["title"]).strip("_")[:80] or "blog"
    return Response(
        buffer.getvalue(), media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}.pdf"'},
    )
