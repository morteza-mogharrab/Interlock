"""Run the control plane: ``interlock-control-plane``."""

from __future__ import annotations

import os

import uvicorn


def main() -> None:
    uvicorn.run(
        "interlock_control_plane.app:create_app",
        factory=True,
        host=os.getenv("INTERLOCK_HOST", "0.0.0.0"),  # noqa: S104 - container default
        port=int(os.getenv("INTERLOCK_PORT", "8000")),
    )


if __name__ == "__main__":
    main()
