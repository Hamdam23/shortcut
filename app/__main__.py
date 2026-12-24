import os
import sys

import uvicorn

from .config import PASSWORD

if __name__ == "__main__":
    if len(PASSWORD) < 12:
        sys.exit("Set APP_PASSWORD to at least 12 characters: this page is reachable from the internet.")
    # Only the web server in front of it (Caddy) can reach this port.
    uvicorn.run("app.server:app", host="127.0.0.1", port=int(os.environ.get("PORT") or 8765), log_level="warning",
                timeout_graceful_shutdown=3)
