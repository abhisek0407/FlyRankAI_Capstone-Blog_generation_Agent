# M2 - Walking skeleton

This stage demonstrates one complete request path:

`POST /blogs` -> validate request -> create a draft -> save to MongoDB Atlas -> fetch the saved record -> return it.

The draft content is intentionally deterministic in M2. The LLM workflow, authentication, PDF reporting, and the full portal are later stages.

## Run

1. Create a virtual environment and install dependencies:

   ```powershell
   py -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   ```

2. Copy `.env.example` to `.env` and replace the Atlas username/password. In Atlas, create a database user and allow your development IP address.
3. Start the API:

   ```powershell
   uvicorn main:app --reload
   ```

4. Open `http://127.0.0.1:8000/docs` and call `POST /blogs` with:

   ```json
   { "topic": "How vector databases work" }
   ```

A successful request returns HTTP 201 with the blog ID and content read back from Atlas. Invalid topic input returns HTTP 422. If Atlas is not configured or reachable, the endpoint returns HTTP 503.
