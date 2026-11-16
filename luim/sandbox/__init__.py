"""Sandboxes for executing commands and hands-on practice environments.

* :mod:`luim.sandbox.models`     SandboxSpec, results, image allow-list
* :mod:`luim.sandbox.backend`    ContainerBackend protocol + Docker SDK backend
* :mod:`luim.sandbox.manager`    SandboxManager (create / exec / validate / teardown / reaper)
* :mod:`luim.sandbox.starter`    starter templates, example validators, in-memory tar
* :mod:`luim.sandbox.validation` strict validator-output parsing, script lint
"""

from luim.sandbox.models import (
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
