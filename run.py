#!/usr/bin/env python3
"""Local ASGI launcher. Install the ASGI extra and apply migrations first."""
import os

from dotenv import load_dotenv


def main():
    load_dotenv()
    if os.getenv("AXIOM_ENV", "development").lower() == "production":
        raise RuntimeError("Do not use the development launcher in production")
    import uvicorn

    uvicorn.run("axiom.asgi:create_asgi_app", factory=True, host="127.0.0.1",
                port=int(os.getenv("PORT", "5000")))


if __name__ == "__main__":
    main()
