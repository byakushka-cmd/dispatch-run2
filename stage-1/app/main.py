"""Start the service: `python -m app.main`. Reads $PORT (default 8080) and $DATA_DIR
(default ./data)."""
from __future__ import annotations

import os

from .server import Server
from .service import Service


def main() -> None:
    port = int(os.environ.get("PORT", "8080"))
    data_dir = os.environ.get("DATA_DIR", os.path.join(os.getcwd(), "data"))
    service = Service(data_dir)
    server = Server(("0.0.0.0", port), service)
    print(f"dispatch listening on {port}, data in {data_dir}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
