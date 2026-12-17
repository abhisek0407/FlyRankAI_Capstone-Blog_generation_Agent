from __future__ import annotations
import operator
import json
from typing import TypedDict,List, Annotated,Optional,Literal
import os
import re
from io import BytesIO
from pathlib import Path
from dotenv import load_dotenv
load_dotenv()
from pydantic import BaseModel,Field
from langgraph.graph import StateGraph,START,END
from langgraph.types import Send
from datetime import date,timedelta
from langchain_core.messages import SystemMessage,HumanMessage
from langchain_core.output_parsers import PydanticOutputParser
from langchain_core.prompts import ChatPromptTemplate
from langchain_openai import ChatOpenAI
from langchain_community.tools.tavily_search import TavilySearchResults

class Task(BaseModel):
    id:int
    title:str
    goal:str=Field(...,description="One sentence describing what the reader should be able to do/understand after this section.")
    bullets: List[str] = Field(
        ...,
        min_length=3,
        max_length=6,
        description="3–6 concrete, non-overlapping subpoints to cover in this section.",
    )
    target_words: int = Field(..., description="Target word count for this section (120–550).")

    tags: List[str] = Field(default_factory=list)
    requires_research: bool = False
    requires_citations: bool = False
    requires_code: bool = False

class Plan(BaseModel):
    blog_title: str
    audience: str
    tone: str
    blog_kind: Literal["explainer", "tutorial", "news_roundup", "comparison", "system_design"] = "explainer"
    constraints: List[str] = Field(default_factory=list)
    tasks: List[Task]


class EvidenceItem(BaseModel):
    title: str
    url: str
    published_at: Optional[str] = None  # keep if Tavily provides; DO NOT rely on it
    snippet: Optional[str] = None
    source: Optional[str] = None


class RouterDecision(BaseModel):
    needs_research: bool
    mode: Literal["closed_book", "hybrid", "open_book"]
    queries: List[str] = Field(default_factory=list)


class EvidencePack(BaseModel):
    evidence: List[EvidenceItem] = Field(default_factory=list)

class imageSpec(BaseModel):
    placeholder: str = Field(..., description="e.g. [[IMAGE_1]]")
    filename: str = Field(..., description="Save under images/, e.g. qkv_flow.png")
    alt: str
    caption: str
    prompt: str = Field(..., description="Prompt to send to the image model.")
    size: Literal["1024x1024", "1024x1536", "1536x1024"] = "1024x1024"
    quality: Literal["low", "medium", "high"] = "medium"

class GlobalImagePlan(BaseModel):
    md_with_placeholders:str
    images:List[imageSpec]=Field(default_factory=list)

class State(TypedDict):
    topic:str
    mode:str
    needs_research:bool
    queries:List[str]
    evidence:List[EvidenceItem]
    plan:Optional[Plan]
    as_of: str
    recency_days: int
    sections:Annotated[List[tuple[int,str]],operator.add]
    merged_md: str
    md_with_placeholders: str
    image_specs: List[dict]
    images: List[dict]
    final: str

llm = ChatOpenAI(
    model="openrouter/free",
    base_url="https://openrouter.ai/api/v1",
    api_key=os.getenv("OPENROUTER_API_KEY"),
    temperature=0.1,
    timeout=60,
    max_retries=1
)

ROUTER_SYSTEM = """You are a routing module for a technical blog planner.

Decide whether web research is needed BEFORE planning.

Modes:
- closed_book (needs_research=false):
  Evergreen topics where correctness does not depend on recent facts (concepts, fundamentals).
- hybrid (needs_research=true):
  Mostly evergreen but needs up-to-date examples/tools/models to be useful.
- open_book (needs_research=true):
  Mostly volatile: weekly roundups, "this week", "latest", rankings, pricing, policy/regulation.

If needs_research=true:
- Output 3–10 high-signal queries.
- For open_book weekly roundup, include queries reflecting last 7 days.
"""

def _heuristic_router_decision(topic: str) -> RouterDecision:
    """
    Safe fallback for providers/models that return non-JSON text (for example,
    'User Safety: safe') instead of the requested structured response.
    """
    text = (topic or "").lower()
    volatile_terms = (
        "latest", "current", "today", "this week", "news", "2026",
        "price", "pricing", "ranking", "policy", "regulation", "election",
        "war", "conflict", "relationship", "geopolitical", "india-pak",
        "india pak", "pakistan", "funding", "release", "roundup",
    )
    if any(term in text for term in volatile_terms):
        mode = "open_book"
        needs_research = True
        queries = [
            f"{topic} latest developments as of {date.today().isoformat()}",
            f"{topic} recent updates analysis reliable sources",
            f"{topic} official statements and reputable news coverage",
        ]
    else:
        mode = "closed_book"
        needs_research = False
        queries = []
    return RouterDecision(needs_research=needs_research, mode=mode, queries=queries)


def _parse_router_json(raw: str) -> RouterDecision:
    """Parse a RouterDecision from plain JSON, including JSON wrapped in fences."""
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("Router returned an empty response.")
    cleaned = raw.strip()
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        payload = json.loads(cleaned)
    except json.JSONDecodeError:
        # Some providers prepend/append text; try to isolate the first JSON object.
        match = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
        if not match:
            raise ValueError(f"Router response was not JSON: {cleaned[:250]!r}")
        payload = json.loads(match.group(0))
    return RouterDecision.model_validate(payload)


def router_node(state: State) -> dict:
    topic = state["topic"]
    messages = [
        SystemMessage(content=ROUTER_SYSTEM + """

Return exactly one JSON object with these keys:
- needs_research: boolean
- mode: "closed_book", "hybrid", or "open_book"
- queries: array of strings
Do not return explanations, safety labels, markdown, or any text outside the JSON object.
"""),
        HumanMessage(content=f"Topic: {topic}\nAs-of date: {state['as_of']}"),
    ]

    decision = None
    # First try the provider's structured-output mode.
    try:
        candidate = llm.with_structured_output(RouterDecision).invoke(messages)
        if isinstance(candidate, RouterDecision):
            decision = candidate
        elif isinstance(candidate, dict):
            decision = RouterDecision.model_validate(candidate)
        elif isinstance(candidate, str):
            decision = _parse_router_json(candidate)
    except Exception as exc:
        print(f"Structured router output failed; trying plain JSON: {type(exc).__name__}: {exc}")

    # OpenRouter free models do not all support structured output reliably.
    if decision is None:
        try:
            raw_response = llm.invoke(messages)
            raw_content = getattr(raw_response, "content", raw_response)
            if isinstance(raw_content, list):
                raw_content = "".join(
                    part.get("text", "") if isinstance(part, dict) else str(part)
                    for part in raw_content
                )
            decision = _parse_router_json(str(raw_content))
        except Exception as exc:
            print(f"Plain JSON router output failed; using topic-based fallback: {type(exc).__name__}: {exc}")
            decision = _heuristic_router_decision(topic)

    if decision.mode == "open_book":
        recency_days = 7
    elif decision.mode == "hybrid":
        recency_days = 45
    else:
        recency_days = 3650

    return {
        "needs_research": decision.needs_research,
        "mode": decision.mode,
        "queries": decision.queries,
        "recency_days": recency_days,
    }

def route_next(state:State)->str:
    return "research" if state["needs_research"] else "orchestrator"

def _tavily_search(query: str, max_results: int = 5) -> List[dict]:
    if not os.getenv("TAVILY_API_KEY"):
        return []
    try:
       from langchain_community.tools.tavily_search import TavilySearchResults
       tool = TavilySearchResults(max_results=max_results)
       results = tool.invoke({"query": query})

       normalized: List[dict] = []
       for r in results or []:
           normalized.append(
               {
                   "title": r.get("title") or "",
                   "url": r.get("url") or "",
                   "snippet": (r.get("content") or r.get("snippet") or "")[:700],
                   "published_at": r.get("published_date") or r.get("published_at"),
                   "source": r.get("source"),
               }
           )
       return normalized
    except Exception as exc:
        print(f"Tavily search failed: {type(exc).__name__}: {exc}")
        return []

def _iso_to_date(s: Optional[str]) -> Optional[date]:
    if not s:
        return None
    try:
        return date.fromisoformat(s[:10])
    except Exception:
        return None
    
RESEARCH_SYSTEM = """You are a research synthesizer for technical writing.

Given raw web search results, produce a deduplicated list of EvidenceItem objects.

Rules:
- Only include items with a non-empty url.
- Prefer relevant + authoritative sources (company blogs, docs, reputable outlets).
- If a published date is explicitly present in the result payload, keep it as YYYY-MM-DD.
  If missing or unclear, set published_at=null. Do NOT guess.
- Keep snippets short.
- Deduplicate by URL.
"""
def research_node(state:State)->dict:
    queries=(state.get("queries",[]) or [])
   
    raw_results:List[dict]=[]
    for q in queries[:5]:
        raw_results.extend(_tavily_search(q, max_results=2))
    raw_results = raw_results[:10]

    if not raw_results:
        return {"evidence": []}

    compact_results = []
    for item in raw_results:
        compact_results.append({
            "title": str(item.get("title") or "")[:240],
            "url": str(item.get("url") or "")[:1000],
            "published_at": item.get("published_at"),
            "snippet": str(item.get("snippet") or "")[:700],
            "source": item.get("source"),
        })

    dedup = {}
    try:
        extractor = llm.with_structured_output(EvidencePack)
        pack = extractor.invoke(
            [
                SystemMessage(content=RESEARCH_SYSTEM + "\nReturn at most 10 items. Keep each snippet under 300 characters. Do not add information."),
                HumanMessage(content=(
                    f"As-of date: {state['as_of']}\n"
                    f"Recency days: {state['recency_days']}\n"
                    f"Raw results (JSON):\n{json.dumps(compact_results, ensure_ascii=False)}"
                )),
            ]
        )
        for item in pack.evidence:
            if item.url:
                dedup[item.url] = item
    except Exception as exc:
        # Research is helpful but should not block the rest of the writing graph
        # when a free model truncates structured JSON or a provider is unavailable.
        print(f"Research extraction failed; using bounded search results: {type(exc).__name__}: {exc}")
        for item in compact_results:
            if item.get("url"):
                try:
                    evidence_item = EvidenceItem(
                        title=item["title"] or item["url"], url=item["url"],
                        published_at=item.get("published_at"), snippet=item["snippet"],
                        source=item.get("source"),
                    )
                    dedup[evidence_item.url] = evidence_item
                except Exception:
                    continue
    evidence = list(dedup.values())

    if state.get("mode") == "open_book":
        as_of = date.fromisoformat(state["as_of"])
        cutoff = as_of - timedelta(days=int(state["recency_days"]))
        evidence = [e for e in evidence if (d := _iso_to_date(e.published_at)) and d >= cutoff]

    return {"evidence": evidence}

ORCH_SYSTEM = """You are a senior technical writer and developer advocate.
Your job is to produce a highly actionable outline for a technical blog post.

Hard requirements:
- Create exactly 3 sections (tasks) suitable for the topic and audience.
- Each task must include:
  1) goal (1 sentence)
  2) 3–6 bullets that are concrete, specific, and non-overlapping
  3) target word count (120–550)

Quality bar:
- Assume the reader is a developer; use correct terminology.
- Bullets must be actionable: build/compare/measure/verify/debug.
- Ensure the overall plan includes at least 2 of these somewhere:
  * minimal code sketch / MWE (set requires_code=True for that section)
  * edge cases / failure modes
  * performance/cost considerations
  * security/privacy considerations (if relevant)
  * debugging/observability tips

Grounding rules:
- Mode closed_book: keep it evergreen; do not depend on evidence.
- Mode hybrid:
  - Use evidence for up-to-date examples (models/tools/releases) in bullets.
  - Mark sections using fresh info as requires_research=True and requires_citations=True.
- Mode open_book:
  - Set blog_kind = "news_roundup".
  - Every section is about summarizing events + implications.
  - DO NOT include tutorial/how-to sections unless user explicitly asked for that.
  - If evidence is empty or insufficient, create a plan that transparently says "insufficient sources"
    and includes only what can be supported.

Output must strictly match the Plan schema.
"""
def orchestrator_node(state: State) -> dict:
    # planner = llm.with_structured_output(Plan)
    parser = PydanticOutputParser(pydantic_object=Plan)
    evidence = state.get("evidence", [])
    mode = state.get("mode", "closed_book")
    forced_kind = "news_roundup" if mode == "open_book" else None
    response = llm.invoke(
        [
            SystemMessage(content=ORCH_SYSTEM + "\n\nReturn valid JSON only. No analysis or markdown fences."),
            HumanMessage(
                content=(
                    f"Topic: {state['topic']}\n"
                    f"Mode: {mode}\n\n"
                    f"As-of: {state['as_of']} (recency_days={state['recency_days']})\n"
                    f"Evidence (ONLY use for fresh claims; may be empty):\n"
                    # f"{[e.model_dump() for e in evidence][:16]}"
                    f"{[e.model_dump() if hasattr(e, 'model_dump') else e for e in evidence][:16]}\n\n"
                    f"{parser.get_format_instructions()}\\n\\n"
                    f"{'Force blog_kind=news_roundup' if forced_kind else ''}\n\n"
                    "Return only one valid JSON object matching the schema. "
                    "Do not include reasoning, markdown fences, or text before/after the JSON."
                )
            ),
        ]
    )
    try:
        plan = parser.parse(response.content)
    except Exception as first_error:
        # Ask the model to repair its previous response instead of crashing immediately.
        repair_messages = [
            SystemMessage(content="You repair invalid JSON. Return only valid JSON matching the supplied schema. Do not explain."),
            HumanMessage(content=(
                f"Topic: {state['topic']}\\nMode: {mode}\\n"
                f"Required schema/instructions:\n{parser.get_format_instructions()}\n"
                f"Previous invalid output:\n{response.content}\n"
                f"Parsing error:\n{first_error}\n"
                "Produce a corrected JSON object. Follow the requirements: exactly 3 tasks; "
                "each task has 3-6 bullets and target_words between 120 and 550."
            )),
        ]
        repaired = llm.invoke(repair_messages)
        plan = parser.parse(repaired.content)

    if forced_kind:
        plan.blog_kind = "news_roundup"

    if len(plan.tasks) != 3:
        raise ValueError(f"Planner returned {len(plan.tasks)} tasks; expected exactly 3.")
    for task in plan.tasks:
        if not 3 <= len(task.bullets) <= 6:
            raise ValueError(f"Task {task.id} must contain 3-6 bullets.")
        if not 120 <= task.target_words <= 550:
            raise ValueError(f"Task {task.id} target_words must be between 120 and 550.")


    return {"plan": plan}

def fanout(state: State):
    assert state["plan"] is not None
    return [
        Send(
            "worker",
            {
                "task": task.model_dump(),
                "topic": state["topic"],
                "mode": state["mode"],
                "as_of": state["as_of"],
                "recency_days": state["recency_days"],
                "plan": state["plan"].model_dump(),
                "evidence": [e.model_dump() for e in state.get("evidence", [])],
            },
        )
        for task in state["plan"].tasks
    ]

WORKER_SYSTEM = """You are a senior technical writer and developer advocate.
Write ONE section of a technical blog post in Markdown.

Hard constraints:
- Follow the provided Goal and cover ALL Bullets in order (do not skip or merge bullets).
- Stay close to Target words (±15%).
- Output ONLY the section content in Markdown (no blog title H1, no extra commentary).
- Start with a '## <Section Title>' heading.

Scope guard:
- If blog_kind == "news_roundup": do NOT turn this into a tutorial/how-to guide.
  Do NOT teach web scraping, RSS, automation, or "how to fetch news" unless bullets explicitly ask for it.
  Focus on summarizing events and implications.

Grounding policy:
- If mode == open_book:
  - Do NOT introduce any specific event/company/model/funding/policy claim unless it is supported by provided Evidence URLs.
  - For each event claim, attach a source as a Markdown link: ([Source](URL)).
  - Only use URLs provided in Evidence. If not supported, write: "Not found in provided sources."
- If requires_citations == true:
  - For outside-world claims, cite Evidence URLs the same way.
- Evergreen reasoning is OK without citations unless requires_citations is true.

Code:
- If requires_code == true, include at least one minimal, correct code snippet relevant to the bullets.

Style:
- Short paragraphs, bullets where helpful, code fences for code.
- Avoid fluff/marketing. Be precise and implementation-oriented.
"""
def worker_node(payload: dict) -> dict:
    
    task = Task(**payload["task"])
    plan = Plan(**payload["plan"])
    evidence = [EvidenceItem(**e) for e in payload.get("evidence", [])]
    topic = payload["topic"]
    mode = payload.get("mode", "closed_book")

    bullets_text = "\n- " + "\n- ".join(task.bullets)

    evidence_text = ""
    if evidence:
        evidence_text = "\n".join(
            f"- {e.title} | {e.url} | {e.published_at or 'date:unknown'}".strip()
            for e in evidence[:20]
        )

    section_md = llm.invoke(
        [
            SystemMessage(content=WORKER_SYSTEM),
            HumanMessage(
                content=(
                    f"Blog title: {plan.blog_title}\n"
                    f"Audience: {plan.audience}\n"
                    f"Tone: {plan.tone}\n"
                    f"Blog kind: {plan.blog_kind}\n"
                    f"Constraints: {plan.constraints}\n"
                    f"Topic: {topic}\n"
                    f"Mode: {mode}\n\n"
                    f"As-of: {payload.get('as_of')} (recency_days={payload.get('recency_days')})\n\n"
                    f"Section title: {task.title}\n"
                    f"Goal: {task.goal}\n"
                    f"Target words: {task.target_words}\n"
                    f"Tags: {task.tags}\n"
                    f"requires_research: {task.requires_research}\n"
                    f"requires_citations: {task.requires_citations}\n"
                    f"requires_code: {task.requires_code}\n"
                    f"Bullets:{bullets_text}\n\n"
                    f"Evidence (ONLY use these URLs when citing):\n{evidence_text}\n"
                )
            ),
        ]
    ).content.strip()

    return {"sections": [(task.id, section_md)]}

def merge_content(state: State) -> dict:

    plan = state["plan"]
    if plan is None:
        raise ValueError("merge_content called without plan.")
    ordered_sections = [md for _, md in sorted(state["sections"], key=lambda x: x[0])]
    body = "\n\n".join(ordered_sections).strip()
    merged_md = f"# {plan.blog_title}\n\n{body}\n"
    return {"merged_md": merged_md}


DECIDE_IMAGES_SYSTEM = """You are an expert technical editor.
Decide if images/diagrams are needed for THIS blog.

Rules:
- Max 2 images total.
- Each image must materially improve understanding (diagram/flow/table-like visual).
- Insert placeholders exactly: [[IMAGE_1]], [[IMAGE_2]].
- If no images needed: md_with_placeholders must equal input and images=[].
- Avoid decorative images; prefer technical diagrams with short labels.
Return strictly GlobalImagePlan.
"""

def decide_images(state: State) -> dict:
    
    planner = llm.with_structured_output(GlobalImagePlan)
    merged_md = state["merged_md"]
    plan = state["plan"]
    assert plan is not None

    image_plan = planner.invoke(
        [
            SystemMessage(content=DECIDE_IMAGES_SYSTEM),
            HumanMessage(
                content=(
                    f"Blog kind: {plan.blog_kind}\n"
                    f"Topic: {state['topic']}\n\n"
                    "Insert placeholders + propose image prompts.\n\n"
                    f"{merged_md}"
                )
            ),
        ]
    )

    return {
        "md_with_placeholders": image_plan.md_with_placeholders,
        "image_specs": [img.model_dump() for img in image_plan.images],
    }
def _gemini_generate_image_bytes(prompt: str) -> bytes:
    """
    Generate an image with Gemini. Requires google-genai and GEMINI_API_KEY.
    Raises an exception when the API is unavailable; the caller uses a local
    Matplotlib fallback so the blog can still contain real image files.
    """
    from google import genai
    from google.genai import types

    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY is not set.")

    client = genai.Client(api_key=api_key)
    resp = client.models.generate_content(
        model="gemini-2.5-flash-image",
        contents=prompt,
        config=types.GenerateContentConfig(response_modalities=["IMAGE"]),
    )

    parts = getattr(resp, "parts", None)
    if not parts and getattr(resp, "candidates", None):
        try:
            parts = resp.candidates[0].content.parts
        except Exception:
            parts = None

    for part in parts or []:
        inline = getattr(part, "inline_data", None)
        if inline and getattr(inline, "data", None):
            return inline.data

    raise RuntimeError("Gemini returned no image bytes.")


def _create_fallback_diagram(spec: dict) -> bytes:
    """
    Create a local technical diagram when the image API is unavailable.
    The fallback is a real PNG, not an image-generation placeholder.
    Requires matplotlib.
    """
    import matplotlib.pyplot as plt
    from matplotlib.patches import FancyBboxPatch, FancyArrowPatch, Rectangle
    import numpy as np

    description = " ".join([
        str(spec.get("caption", "")),
        str(spec.get("alt", "")),
        str(spec.get("prompt", "")),
        str(spec.get("filename", "")),
    ]).lower()

    fig, ax = plt.subplots(figsize=(12, 6.5))
    ax.set_xlim(0, 12)
    ax.set_ylim(0, 7)
    ax.axis("off")

    def box(x, y, w, h, label, fontsize=11):
        patch = FancyBboxPatch(
            (x, y), w, h,
            boxstyle="round,pad=0.12",
            linewidth=1.5,
            edgecolor="#334155",
            facecolor="#eaf2ff",
        )
        ax.add_patch(patch)
        ax.text(x + w/2, y + h/2, label, ha="center", va="center",
                fontsize=fontsize, color="#172033", wrap=True)

    def arrow(x1, y1, x2, y2, label=None):
        ax.add_patch(FancyArrowPatch(
            (x1, y1), (x2, y2), arrowstyle="-|>",
            mutation_scale=14, linewidth=1.4, color="#475569"
        ))
        if label:
            ax.text((x1+x2)/2, (y1+y2)/2 + 0.18, label,
                    ha="center", va="bottom", fontsize=9, color="#334155")

    if "causal" in description or "mask" in description:
        ax.set_title("Causal Attention Mask", fontsize=17, pad=16, weight="bold")
        n = 6
        matrix = np.tril(np.ones((n, n)))
        ax.imshow(matrix, cmap=plt.matplotlib.colors.ListedColormap(["#f1f5f9", "#2563eb"]),
                  vmin=0, vmax=1, extent=(0, n, n, 0))
        for i in range(n):
            for j in range(n):
                ax.text(j + 0.5, i + 0.5, "✓" if j <= i else "×",
                        ha="center", va="center",
                        color="white" if j <= i else "#64748b", fontsize=13)
        ax.set_xticks(np.arange(n) + 0.5, [f"Token {i+1}" for i in range(n)], rotation=35, ha="right")
        ax.set_yticks(np.arange(n) + 0.5, [f"Token {i+1}" for i in range(n)])
        ax.set_xlabel("Keys / positions available to attend to")
        ax.set_ylabel("Query position")
        ax.text(3, 6.65, "Blue = allowed (current and previous tokens)   Grey = future tokens blocked",
                ha="center", fontsize=10)
        ax.set_xlim(0, n)
        ax.set_ylim(n, 0)

    elif "linformer" in description or "low-rank" in description or "projection" in description:
        ax.set_title("Linformer: Compressing Key/Value Sequences", fontsize=17, pad=18, weight="bold")
        box(0.4, 4.7, 2.1, 1.0, "Keys K\n(N × d)")
        box(0.4, 2.5, 2.1, 1.0, "Values V\n(N × d)")
        box(3.5, 4.7, 1.8, 1.0, "Projection Eᵀ\n(k × N)")
        box(3.5, 2.5, 1.8, 1.0, "Projection Fᵀ\n(k × N)")
        box(6.5, 4.7, 2.0, 1.0, "Compressed K′\n(k × d)")
        box(6.5, 2.5, 2.0, 1.0, "Compressed V′\n(k × d)")
        box(9.5, 3.6, 2.0, 1.0, "Attention\nO(Nk)")
        arrow(2.5, 5.2, 3.5, 5.2)
        arrow(2.5, 3.0, 3.5, 3.0)
        arrow(5.3, 5.2, 6.5, 5.2)
        arrow(5.3, 3.0, 6.5, 3.0)
        arrow(8.5, 5.2, 9.5, 4.35)
        arrow(8.5, 3.0, 9.5, 3.85)
        ax.text(6, 1.2, "Sequence length is reduced from N to k (k < N), lowering attention cost.",
                ha="center", fontsize=11, color="#334155")

    else:
        ax.set_title("Scaled Dot-Product Self-Attention", fontsize=17, pad=18, weight="bold")
        box(0.4, 2.9, 1.5, 1.0, "Input X\n(B × N × d)")
        box(2.6, 5.0, 1.5, 0.9, "Q = XWq")
        box(2.6, 2.9, 1.5, 0.9, "K = XWk")
        box(2.6, 0.8, 1.5, 0.9, "V = XWv")
        box(5.0, 4.0, 1.8, 1.0, "QKᵀ / √dₖ\nLogits")
        box(7.5, 4.0, 1.6, 1.0, "Softmax\nAttention")
        box(9.8, 2.9, 1.7, 1.0, "Attention × V\nOutput")
        arrow(1.9, 3.65, 2.6, 5.35)
        arrow(1.9, 3.4, 2.6, 3.35)
        arrow(1.9, 3.15, 2.6, 1.25)
        arrow(4.1, 5.35, 5.0, 4.75)
        arrow(4.1, 3.35, 5.0, 4.25)
        arrow(4.1, 1.25, 9.8, 3.15, "values")
        arrow(6.8, 4.5, 7.5, 4.5)
        arrow(9.1, 4.3, 9.8, 3.8)
        ax.text(6, 0.25, "Attention(Q, K, V) = softmax(QKᵀ / √dₖ)V",
                ha="center", fontsize=12, color="#334155")

    fig.tight_layout()
    buffer = BytesIO()
    fig.savefig(buffer, format="png", dpi=180, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    buffer.seek(0)
    return buffer.getvalue()



def _safe_slug(title: str) -> str:
    s = title.strip().lower()
    s = re.sub(r"[^a-z0-9 _-]+", "", s)
    s = re.sub(r"\s+", "_", s).strip("_")
    return s or "blog"


def generate_and_place_images(state: State) -> dict:
    """
    Generate images (Gemini, with a local Matplotlib fallback), save them under
    images/ and replace each placeholder with a Markdown image link. The caller
    persists the resulting Markdown to MongoDB.
    """
    plan = state.get("plan")
    if plan is None:
        raise ValueError("Cannot produce the blog: state['plan'] is missing.")

    md = state.get("md_with_placeholders") or state.get("merged_md") or ""
    if not md.strip():
        raise ValueError(
            "Cannot produce the blog because both md_with_placeholders and "
            "merged_md are empty. Check merge_content and worker outputs."
        )

    image_specs = state.get("image_specs", []) or []

    # No images requested: return Markdown for persistence by the caller.
    if not image_specs:
        md = re.sub(r"\[\[IMAGE_\d+\]\]", "", md).strip() + "\n"
        return {"final": md}

    # Vercel functions have an ephemeral, mostly read-only project directory.
    # Do not create images/ or write PNG files there: that raises OSError and
    # would leave Markdown links pointing to files that cannot be served anyway.
    # Keep the blog workflow intact and turn planned diagrams into useful text.
    if os.getenv("VERCEL") == "1" or os.getenv("AWS_LAMBDA_FUNCTION_NAME"):
        for index, spec in enumerate(image_specs, start=1):
            placeholder = spec.get("placeholder", f"[[IMAGE_{index}]]")
            caption = (spec.get("caption") or "Diagram omitted in hosted deployment.").strip()
            alt = (spec.get("alt") or "").strip()
            description = f"> **Diagram:** {caption}"
            if alt:
                description += f"\n>\n> {alt}"
            md = md.replace(placeholder, description)
        md = re.sub(r"\[\[IMAGE_\d+\]\]", "", md).strip() + "\n"
        if len(md.strip()) < 30:
            fallback_md = (state.get("merged_md") or "").strip()
            if len(fallback_md) >= 30:
                md = fallback_md + "\n"
            else:
                raise ValueError("Refusing to return an empty/near-empty blog.")
        return {"final": md}

    images_dir = Path("images")
    images_dir.mkdir(exist_ok=True)

    for index, spec in enumerate(image_specs, start=1):
        placeholder = spec.get("placeholder", f"[[IMAGE_{index}]]")
        filename = os.path.basename(spec.get("filename") or f"diagram_{index}.png")
        if not filename.lower().endswith(".png"):
            filename = f"{os.path.splitext(filename)[0]}.png"
        out_path = images_dir / filename

        # generate only if needed
        if not out_path.exists():
            try:
                image_bytes = _gemini_generate_image_bytes(spec.get("prompt", ""))
                if not image_bytes:
                    raise RuntimeError("Image API returned empty image bytes.")
                print(f"Generated image with Gemini: {filename}")
            except Exception as api_error:
                print(
                    f"Gemini image generation failed for {filename}: "
                    f"{type(api_error).__name__}: {api_error}"
                )
                try:
                    image_bytes = _create_fallback_diagram(spec)
                    if not image_bytes:
                        raise RuntimeError("Fallback did not create image bytes.")
                    print(f"Created fallback diagram: {filename}")
                except Exception as fallback_error:
                    print(
                        f"Fallback diagram failed for {filename}: "
                        f"{type(fallback_error).__name__}: {fallback_error}"
                    )
                    md = md.replace(
                        placeholder,
                        f"> **[IMAGE UNAVAILABLE]** {spec.get('caption', '')}\n>\n"
                        f"> **Alt:** {spec.get('alt', '')}\n",
                    )
                    continue
            out_path.write_bytes(image_bytes)

        img_md = f"![{spec.get('alt', 'Technical diagram')}](images/{filename})\n*{spec.get('caption', '')}*"
        md = md.replace(placeholder, img_md)

    md = re.sub(r"\[\[IMAGE_\d+\]\]", "", md).strip() + "\n"
    if len(md.strip()) < 30:
        fallback_md = (state.get("merged_md") or "").strip()
        if len(fallback_md) >= 30:
            md = fallback_md + "\n"
        else:
            raise ValueError(
                f"Refusing to return an empty/near-empty blog "
                f"(content length={len(md.strip())})."
            )

    return {"final": md}


reducer_graph = StateGraph(State)
reducer_graph.add_node("merge_content", merge_content)
reducer_graph.add_node("decide_images", decide_images)
reducer_graph.add_node("generate_and_place_images", generate_and_place_images)
reducer_graph.add_edge(START, "merge_content")
reducer_graph.add_edge("merge_content", "decide_images")
reducer_graph.add_edge("decide_images", "generate_and_place_images")
reducer_graph.add_edge("generate_and_place_images", END)
reducer_subgraph = reducer_graph.compile()


g = StateGraph(State)
g.add_node("router", router_node)
g.add_node("research", research_node)
g.add_node("orchestrator", orchestrator_node)
g.add_node("worker", worker_node)
g.add_node("reducer", reducer_subgraph)

g.add_edge(START, "router")
g.add_conditional_edges("router", route_next, {"research": "research", "orchestrator": "orchestrator"})
g.add_edge("research", "orchestrator")

g.add_conditional_edges("orchestrator", fanout, ["worker"])
g.add_edge("worker", "reducer")
g.add_edge("reducer", END)

app = g.compile()
app




def generate_blog(topic: str, as_of: Optional[str] = None) -> dict:
    """Run the graph and return Markdown plus in-memory image bytes."""
    topic = (topic or "").strip()
    if not topic:
        raise ValueError("Please provide a blog topic.")

    initial_state = {
        "topic": topic,
        "as_of": as_of or date.today().isoformat(),
        "recency_days": 3650,
        "sections": [],
        "evidence": [],
        "queries": [],
        "image_specs": [],
        "images": [],
    }
    return app.invoke(initial_state)
