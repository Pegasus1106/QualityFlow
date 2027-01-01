"""Model registry adapter (MLflow) with alias resolution to immutable versions.

MLflow aliases are mutable. Anything that routes traffic resolves an alias to a numbered
version once, then pins the application's model_version ID and artifact digest. MLflow is an
operator tool here, not an authorization service.
"""

from __future__ import annotations

from typing import Protocol

from .settings import get_settings


class Registry(Protocol):
    def resolve_alias(self, model_name: str, alias: str) -> str: ...
    def set_alias(self, model_name: str, alias: str, version: str) -> None: ...


class MlflowRegistry:
    def __init__(self, tracking_uri: str):
        from mlflow.tracking import MlflowClient

        self.client = MlflowClient(tracking_uri=tracking_uri, registry_uri=tracking_uri)

    def resolve_alias(self, model_name: str, alias: str) -> str:
        mv = self.client.get_model_version_by_alias(model_name, alias)
        return str(mv.version)

    def set_alias(self, model_name: str, alias: str, version: str) -> None:
        self.client.set_registered_model_alias(model_name, alias, version)


class InMemoryRegistry:
    """Used in tests and when MLflow is not configured."""

    def __init__(self) -> None:
        self.aliases: dict[tuple[str, str], str] = {}

    def resolve_alias(self, model_name: str, alias: str) -> str:
        try:
            return self.aliases[(model_name, alias)]
        except KeyError as exc:
            raise LookupError(f"alias {alias} not set on {model_name}") from exc

    def set_alias(self, model_name: str, alias: str, version: str) -> None:
        self.aliases[(model_name, alias)] = version


_registry: Registry | None = None


def get_registry() -> Registry:
    global _registry
    if _registry is None:
        uri = get_settings().mlflow_tracking_uri
        _registry = MlflowRegistry(uri) if uri else InMemoryRegistry()
    return _registry


def set_registry(reg: Registry | None) -> None:
    global _registry
    _registry = reg
