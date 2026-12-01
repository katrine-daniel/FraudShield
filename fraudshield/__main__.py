"""Run the platform: ``python -m fraudshield`` then open http://127.0.0.1:8000"""

from __future__ import annotations

import argparse

import uvicorn

from .config import load_settings


def main() -> None:
    s = load_settings()
    parser = argparse.ArgumentParser(prog="fraudshield")
    parser.add_argument("--host", default=s.host)
    parser.add_argument("--port", type=int, default=s.port)
    args = parser.parse_args()
    from .api import create_app

    print(f"FraudShield dashboard: http://{args.host}:{args.port}  (data in {s.data_dir})")
    uvicorn.run(create_app(s), host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
