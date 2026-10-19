"""Sandboxes for executing commands and hands-on practice environments.

* :mod:`ddi_ai.sandbox.models`     SandboxSpec, results, image allow-list
* :mod:`ddi_ai.sandbox.backend`    ContainerBackend protocol + Docker SDK backend
* :mod:`ddi_ai.sandbox.manager`    SandboxManager (create / exec / validate / teardown / reaper)
* :mod:`ddi_ai.sandbox.starter`    starter templates, example validators, in-memory tar
* :mod:`ddi_ai.sandbox.validation` strict validator-output parsing, script lint
"""

from ddi_ai.sandbox.models import (
    IMAGE_ALLOW_LIST,
    SandboxHandle,
    SandboxSpec,
    SandboxTask,
    StarterFile,
    ValidationResult,
    ValidatorScript,
)

__all__ = [
    "IMAGE_ALLOW_LIST",
    "SandboxHandle",
    "SandboxSpec",
    "SandboxTask",
    "StarterFile",
    "ValidationResult",
    "ValidatorScript",
]
