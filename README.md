# FlyRank Blog Agent Capstone - M4 Run Guide

This folder contains the staged capstone application, based on the existing LangGraph blog writer. M4 makes the current build runnable by another developer. The API and Streamlit portal use the same generation workflow; generated Markdown and blog metadata are saved in MongoDB Atlas, then fetched for the portal history/preview. Image files are kept locally under `images/`.

## Concepts implemented (five, no swaps)

| Concept from the brief | Implementation in this repository |
| --- | --- |
| API endpoints | `main.py`: health, registration/login, blog generation/history/detail, PDF report, and LLM usage routes; request validation and status codes |
| Database | `database.py` and `storage.py`: MongoDB Atlas users, blogs, and audit records that persist across restarts |
| Authentication | `security.py` and `main.py`: bcrypt password hashes and expiring JWTs protecting blog, report, and usage routes |
| Reporting - PDF | `GET /blogs/{blog_id}/report.pdf`: authenticated PDF export for a saved blog |
| LLM integration | `bwa_backend_streamlit_fixed.py` is the existing LangGraph workflow, invoked by `POST /blogs`; `llm_audit.py` records model, duration, token use, and provider-reported cost when available |

No swaps from the brief's second table are used. The API audit stores `cost_usd` as null only when the model provider does not return cost data; the code does not invent a price.

## Prerequisites

- Windows 10/11 and Python 3.10+
- A MongoDB Atlas cluster, database user, and allowed development IP
- API keys for OpenRouter and Tavily; Gemini is used for image generation when configured (the generator has a local diagram fallback)

## Install and configure

Run these commands in PowerShell from the folder containing `main.py`:

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
Copy-Item .env.example .env
```

Edit `.env` and set:

- `MONGODB_URI` using the Atlas **database user** and password. URL-encode special characters in the password.
- `MONGODB_DATABASE` (defaults to `flyrank_blog_agent`).
- `JWT_SECRET_KEY`: generate a unique value with `python -c "import secrets; print(secrets.token_urlsafe(48))"`.
- `OPENROUTER_API_KEY` and `TAVILY_API_KEY`; set `GEMINI_API_KEY` for image generation.

Never commit `.env`. It is excluded by `.gitignore`.

## Five-minute demo

1. **Terminal 1 - API:**

   ```powershell
   .\.venv\Scripts\Activate.ps1
   uvicorn main:app --reload
   ```

2. **Terminal 2 - portal:**

   ```powershell
   .\.venv\Scripts\Activate.ps1
   streamlit run bwa_frontend_streamlit_fixed.py
   ```

3. Open the Streamlit URL printed in Terminal 2. Choose **Create account**, then register with an email and a password of 10-72 characters.
4. Enter a blog topic and click **Generate Blog**. The existing LangGraph flow routes the topic, researches when needed, plans and drafts sections, and handles optional diagrams.
5. Confirm the Markdown preview appears and the blog is saved in the MongoDB Atlas history. Select it from history after a page reload to show persisted storage. Use the Markdown/PDF download buttons if desired.
6. For the API proof, open `http://127.0.0.1:8000/docs`, authorize with the same account's JWT using `POST /auth/login`, and call `POST /blogs` with `{ "topic": "How vector databases work" }`. The endpoint runs the same graph, writes the result to Atlas, reads it back, and returns the saved blog.

## Optional seeded demo data

With `.env` configured, run:

```powershell
python seed_demo.py
```

Enter a demo email and password when prompted. This inserts one sample blog and a bcrypt-hashed user if that email is new. If the email already exists, enter its matching password or choose another email. The script never prints or stores a plain-text password.

## API and expected responses

- `GET /health` - confirms API and Atlas connectivity.
- `POST /auth/register` and `POST /auth/login` - create account or issue a JWT.
- `POST /blogs` - JWT-protected generation through LangGraph and MongoDB persistence.
- `GET /blogs` and `GET /blogs/{blog_id}` - owner-scoped saved history/detail.
- `GET /blogs/{blog_id}/report.pdf` - owner-scoped PDF report.
- `GET /usage` - owner-scoped LLM usage/cost audit entries.
- Swagger docs: `http://127.0.0.1:8000/docs`.

Invalid request data returns 422, missing/invalid JWT returns 401, duplicate email returns 409, Atlas unavailable returns 503, and generation/provider failures return 502. If Atlas times out, check the cluster status and Network Access IP allowlist. If provider calls fail, check the corresponding API key and provider quota.

## Demo data policy

Use a topic you are comfortable storing in Atlas. The seed script creates only one sample blog per account and stores passwords as bcrypt hashes. Do not use personal or confidential content.

## Capstone requirements checklist

- [x] Problem, audience, 10x target, five concepts, and non-goal are written in the overview draft.
- [x] Five first-table concepts are implemented and mapped to code above; no swaps are used.
- [x] Setup and two-terminal launch commands are documented.
- [x] `.env*`, `.venv`, and generated `images/` artifacts are ignored by Git.
- [x] A repeatable Atlas demo-data seeder and five-minute demo path are included.
- [ ] Replace the name placeholder in the overview filename and document.
- [ ] Run the README demo against the intended Atlas cluster and confirm generation, persistence, PDF download, and usage logging.
- [ ] Confirm a stranger can follow the README on a clean machine.
- [ ] Push this complete project to one new public GitHub repository, then submit that repository URL and the overview document through the portal.

The last four checks require your name, Atlas credentials/provider keys, a clean-machine run, and your GitHub/portal account. The Python sources passed a syntax check. The local API import smoke check did not complete because the existing `.venv` is missing ReportLab; install the full `requirements.txt` before running the app.
