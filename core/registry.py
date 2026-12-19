"""Plugin discovery and fail-closed registry."""

from __future__ import annotations

from importlib import metadata
from typing import Any

from core.errors import PluginError
from core.logging import get_logger, log_event

_logger = get_logger(__name__)

STAGES = (
    "guards",
    "classifiers",
    "verifiers",
    "output_guards",
    "knowledge",
    "actions",
)


class PluginRegistry:
    """Registry managing built-in and entry-point plugins by stage and name."""

    def __init__(self) -> None:
        self._plugins: dict[str, dict[str, Any]] = {stage: {} for stage in STAGES}

    def register(self, stage: str, name: str, plugin: Any) -> None:
        if stage not in self._plugins:
            raise PluginError(f"Unknown plugin stage: {stage}")
        self._plugins[stage][name] = plugin

    def get(self, stage: str, name: str) -> Any:
        if stage not in self._plugins:
            raise PluginError(f"Unknown plugin stage: {stage}")
        if name not in self._plugins[stage]:
            raise PluginError(f"Plugin '{name}' is not registered for stage '{stage}'")
        return self._plugins[stage][name]

    def resolve(self, stage: str, names: list[str]) -> list[Any]:
        return [self.get(stage, name) for name in names]

    def list_stage(self, stage: str) -> list[str]:
        if stage not in self._plugins:
            raise PluginError(f"Unknown plugin stage: {stage}")
        return sorted(self._plugins[stage].keys())

    def discover_entry_points(
        self,
        stage: str,
        *,
        fail_closed: bool = True,
    ) -> list[str]:
        """Discover installed plugins registered via Python entry points.

        When `fail_closed=True` (default), any plugin that fails to load raises
        `PluginError` rather than silently disappearing.
        """
        if stage not in self._plugins:
            raise PluginError(f"Unknown plugin stage: {stage}")
        group = f"repopilot.plugins.{stage}"
        loaded: list[str] = []
        for ep in metadata.entry_points(group=group):
            try:
                plugin_cls = ep.load()
                instance = plugin_cls() if callable(plugin_cls) else plugin_cls
                self.register(stage, ep.name, instance)
                loaded.append(ep.name)
            except Exception as exc:  # noqa: BLE001 - fail loudly via structured log
                log_event(
                    _logger,
                    40,
                    "Failed to load entry-point plugin",
                    stage=stage,
                    plugin=ep.name,
                    error=str(exc),
                )
                if fail_closed:
                    raise PluginError(
                        f"Failed to load entry-point plugin '{ep.name}' for stage '{stage}': {exc}"
                    ) from exc
        return loaded
