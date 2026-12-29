"""Read-only connectors. Local and GCP expose the same tools and result shapes."""
from __future__ import annotations

from .base import parse_time
from .tools import ChangesConnector, OpsConnector, WarehouseConnector


def build_connectors(config: dict) -> list:
    mode = config.get("mode", "local")
    if mode == "local":
        from .local import LocalBackend
        backend = LocalBackend(config)
    elif mode == "gcp":
        from .gcp import GcpBackend
        backend = GcpBackend(config)
    else:
        raise ValueError(f"unknown mode: {mode!r}")
    return connectors_for(backend, config)


def connectors_for(backend, config: dict) -> list:
    now = parse_time(config.get("now"))
    from .health import HealthConnector
    base = [WarehouseConnector(backend, now), OpsConnector(backend, now), ChangesConnector(backend, now)]
    return [*base, HealthConnector(base)]
