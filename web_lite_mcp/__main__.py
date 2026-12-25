import argparse
import logging

import uvicorn

from .config import Settings
from .server import create_app


def main() -> None:
    p = argparse.ArgumentParser(prog="web-lite-mcp")
    p.add_argument("--port", type=int, default=8795)
    a = p.parse_args()
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s %(message)s")
    logging.getLogger("weblite").setLevel(logging.INFO)
    uvicorn.run(create_app(Settings.from_env()), host="127.0.0.1", port=a.port, access_log=False, log_level="warning", server_header=False, limit_concurrency=20)


if __name__ == "__main__":
    main()
