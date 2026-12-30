from __future__ import annotations

_SENTINEL = object()


from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List

import yaml

from ract import config_errors
from ract.manager import Plan, Step
from ract.config_errors import load_yaml


class _SentinelType:
    """Sentinel for default arguments."""


_SENTINEL_DEFAULT: _SentinelType = _SentinelType()


@dataclass
class PreflightValidator:
    """
    Validate a RACT configuration before starting work.
    """

    config_path: Path

    def __init__(
        self, config_path: Path | str | _SentinelType = _SENTINEL_DEFAULT
    ) -> None:
        if isinstance(config_path, _SentinelType):
            resolved: Path | str = "ract.yaml"
        else:
            resolved = config_path
        self.config_path = Path(resolved)

    def validate(self) -> List[Dict[str, Any]]:
        """Return a list of errors; empty list means valid."""
        errors: List[Dict[str, Any]] = []

        if not self.config_path.exists():
            errors.append(
                {
                    "field": "config_path",
                    "message": f"config file not found: {self.config_path}",
                }
            )
            return errors

        try:
            raw = self.config_path.read_text(encoding="utf-8")
            config = load_yaml(raw)
        except yaml.YAMLError as exc:
            errors.append(
                {
                    "field": "config",
                    "message": f"invalid YAML: {config_errors.yaml_problem(exc)}",
                }
            )
            return errors

        if not isinstance(config, dict):
            errors.append(
                {"field": "config", "message": "config must be a YAML mapping"}
            )
            return errors

        if "project" not in config:
            errors.append(
                {"field": "project", "message": "missing required section 'project'"}
            )
        elif not isinstance(config["project"], dict):
            errors.append(
                {"field": "project", "message": "'project' must be a mapping"}
            )
        elif "name" not in config["project"] or not config["project"]["name"]:
            errors.append(
                {
                    "field": "project.name",
                    "message": "missing required field 'project.name'",
                }
            )

        return errors

    def is_valid(self) -> bool:
        """Return True if validation produced no errors."""
        return len(self.validate()) == 0


_plan = Plan(
    assumption="preflight_validator must check that ract.yaml exists and contains required fields",
    confidence=0.95,
    steps=[
        Step(
            action="create PreflightValidator class with validate and is_valid methods",
            provider_hint="internal",
            expected_artifact="src/ract/preflight_validator.py",
        )
    ],
)
# RACT v0.7.2 - Evidence and Replay
