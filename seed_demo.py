"""Create a demo account and one sample blog in the configured MongoDB database."""
from __future__ import annotations

from datetime import datetime, timezone
from getpass import getpass

from dotenv import load_dotenv

from database import get_database
from security import hash_password, verify_password


def main() -> None:
    load_dotenv()
    email = input("Demo account email: ").strip().lower()
    password = getpass("Demo account password (10-72 characters): ")
    if len(password) < 10 or len(password) > 72:
        raise SystemExit("Password must be between 10 and 72 characters.")
    if "@" not in email or "." not in email.rsplit("@", 1)[-1]:
        raise SystemExit("Enter a valid email address.")

    database = get_database()
    user = database.users.find_one({"email": email})
    if user is None:
        from pymongo.errors import DuplicateKeyError
        try:
            result = database.users.insert_one({
                "email": email,
                "password_hash": hash_password(password),
                "created_at": datetime.now(timezone.utc),
            })
            user_id = str(result.inserted_id)
        except DuplicateKeyError:
            user = database.users.find_one({"email": email})
            if user is None:
                raise
            user_id = str(user["_id"])
    else:
        if not verify_password(password, user["password_hash"]):
            raise SystemExit("That email exists with a different password. Choose a new demo email.")
        user_id = str(user["_id"])

    sample = {
        "owner_id": user_id,
        "topic": "How a simple blog API works",
        "title": "A short introduction to a simple blog API",
        "markdown": (
            "# A short introduction to a simple blog API\n\n"
            "This seeded sample demonstrates a saved blog record.\n\n"
            "## Request flow\n\n"
            "A client sends a validated topic, the API creates a draft, MongoDB stores it, "
            "and the API returns the stored record.\n\n"
            "## Next step\n\n"
            "The later project stages extend this skeleton with the selected capstone features."
        ),
        "created_at": datetime.now(timezone.utc),
        "seed_key": "m4_demo_blog_v1",
    }
    database.blogs.update_one(
        {"owner_id": user_id, "seed_key": sample["seed_key"]},
        {"$setOnInsert": sample},
        upsert=True,
    )
    print(f"Demo user and sample blog are ready for {email}.")
    print("The password was not printed or stored as plain text.")


if __name__ == "__main__":
    main()

