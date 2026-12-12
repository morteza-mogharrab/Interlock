"""Run the gateway: ``interlock-gateway`` or ``python -m interlock_gateway``."""

from __future__ import annotations

import logging
import os

import uvicorn


def main() -> None:
    logging.basicConfig(level=os.getenv("INTERLOCK_LOG_LEVEL", "INFO"))
    uvicorn.run(
        "interlock_gateway.app:create_app",
        factory=True,
        host=os.getenv("INTERLOCK_HOST", "0.0.0.0"),  # noqa: S104 - container default
        port=int(os.getenv("INTERLOCK_PORT", "8080")),
    )


if __name__ == "__main__":
    main()
