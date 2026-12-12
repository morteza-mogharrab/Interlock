"""Run the gateway: ``agentos-gateway`` or ``python -m agentos_gateway``."""

from __future__ import annotations

import logging
import os

import uvicorn


def main() -> None:
    logging.basicConfig(level=os.getenv("AGENTOS_LOG_LEVEL", "INFO"))
    uvicorn.run(
        "agentos_gateway.app:create_app",
        factory=True,
        host=os.getenv("AGENTOS_HOST", "0.0.0.0"),  # noqa: S104 - container default
        port=int(os.getenv("AGENTOS_PORT", "8080")),
    )


if __name__ == "__main__":
    main()
