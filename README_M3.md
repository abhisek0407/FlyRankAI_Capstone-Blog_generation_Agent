# M3 - Authentication

M3 adds one concept to the M2 walking skeleton: user authentication. Passwords are hashed with bcrypt, and successful registration or login returns a signed JWT. The `POST /blogs` endpoint now requires that token and stores each blog with its owner's ID.

## Run

1. Create/activate a virtual environment and install dependencies:

   ```powershell
   py -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   ```

2. Copy `.env.example` to `.env`. Set the Atlas URI, database name, and a random `JWT_SECRET_KEY` with at least 32 characters. In Atlas, create a database user and allow your development IP address.
3. Start the API:

   ```powershell
   uvicorn main:app --reload
   ```

4. Open `http://127.0.0.1:8000/docs`.
5. Call `POST /auth/register` with an email and password of 10-72 characters, or call `POST /auth/login` for an existing account. The response includes an access token.
6. In the docs, click **Authorize**, enter the token, then call the protected `POST /blogs` endpoint with `{ "topic": "How vector databases work" }`.

The protected route returns 401 without a valid token. Invalid input returns 422; an existing registration email returns 409. Atlas outages return 503. Tokens expire after 720 minutes by default; change `JWT_EXPIRE_MINUTES` in `.env` to adjust the lifetime.
