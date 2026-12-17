# My 10x Solution - [Your Name and Surname]

## What problem does this solve?

Turning a technical topic into a useful blog takes several separate steps: deciding whether fresh research is needed, collecting sources, outlining sections, drafting the article, and preparing supporting visuals. A solo writer must coordinate those steps manually and then save and format the result for later use. This project brings that workflow together so a writer can start with a topic and receive a structured draft that can be reviewed, saved, and exported.

## Who has this problem?

Solo technical writers, developer advocates, and learners who need a repeatable way to turn technical topics into research-aware blog drafts.

## 10x claim

**Target to measure:** Produce a reviewable first draft at least ten times faster than the same writer's manual process. Measure elapsed time from entering a topic to receiving a complete first draft for comparable topics. Report the measured times before claiming that the target was achieved.

## How is the solution implemented?

The Streamlit portal accepts a topic and sends it through the existing LangGraph workflow. The graph decides whether to research, plans the blog, drafts its sections, and handles optional diagrams. The FastAPI service exposes generation and account routes; MongoDB Atlas stores users, blogs, and LLM usage records. The portal reads saved blogs from Atlas, while protected API routes provide history, PDF reports, and usage records.

## Five concepts implemented

| Concept | Where it lives |
| --- | --- |
| API endpoints | `main.py` - validation, generation, account, blog, PDF, and usage routes |
| Database | `database.py`, `storage.py` - MongoDB Atlas persistence for users, blogs, and LLM audit events |
| Authentication | `security.py`, `main.py` - bcrypt password hashes and JWT-protected routes |
| Reporting - PDF | `main.py` - authenticated PDF report for saved blogs |
| LLM integration | `bwa_backend_streamlit_fixed.py`, `main.py`, `llm_audit.py` - existing graph behind the generation endpoint with request validation and usage/cost audit |

No concept swaps are used.

## Non-goal

This capstone will not build a publishing platform or team collaboration product. It focuses on generating, saving, revisiting, and exporting technical blog drafts.

## Run the project

Configure `.env` using `.env.example` and follow `README.md`. In short, install `requirements.txt`, run `uvicorn main:app --reload` in one terminal, then `streamlit run bwa_frontend_streamlit_fixed.py` in a second terminal. Register an account, generate a topic, and confirm the saved blog appears in MongoDB Atlas history.
