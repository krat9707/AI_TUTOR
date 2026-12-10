#!/usr/bin/env python3
"""Local development launcher. Install dependencies and migrate explicitly first."""
import os

from dotenv import load_dotenv


def main():
    load_dotenv()
    if os.getenv("AXIOM_ENV", "development").lower() == "production":
        raise RuntimeError("Do not use the development launcher in production")
    from axiom import create_app
    app = create_app()
    app.run(host="127.0.0.1", port=int(os.getenv("PORT", "5000")),
            debug=os.getenv("FLASK_DEBUG", "false").lower() == "true", use_reloader=False)


if __name__ == "__main__":
    main()
