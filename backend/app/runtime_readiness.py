"""Validate saved native runtime bindings and report in-progress verification."""

import re

from fastapi import HTTPException


def valid_managed_model_binding(binding, runtime_profile):
    if not isinstance(binding, dict):
        return False
    runtime = binding.get("managed_runtime")
    return (
        isinstance(runtime, dict)
        and set(runtime) == {"profile", "manifest_sha256", "environment_id"}
        and runtime["profile"] == runtime_profile
        and all(
            isinstance(digest, str) and re.fullmatch(r"[a-f0-9]{64}", digest) is not None
            for digest in (
                binding.get("schema_sha256"),
                runtime["manifest_sha256"],
                runtime["environment_id"],
            )
        )
    )


class CapabilityChecking(HTTPException):
    def __init__(self, capability, reason):
        super().__init__(409, reason)
        self.capability = capability


def reject_checking(report, capability):
    if report.get("available") is not True and report.get("readiness") == "checking":
        raise CapabilityChecking(capability, report.get("reason") or "Verifying installed model files")
