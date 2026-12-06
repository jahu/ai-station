"""Endpoint policies participate in existing model and media admission."""

from sqlalchemy import select

from app.inference_endpoints import ENABLED_KEY
from app.models import InferenceEndpoint, Setting


def reserved_devices(session, *, except_endpoint_id=None):
    """Fixed machine projection, with no private account or request data."""
    connection = session.connection()
    switch = connection.scalar(select(Setting.value).where(Setting.key == ENABLED_KEY))
    if not switch or switch.get("enabled") is not True:
        return set()
    return _configured_devices(connection, except_endpoint_id=except_endpoint_id)


def _configured_devices(connection, *, except_endpoint_id=None):
    statement = select(InferenceEndpoint.configuration).where(
        InferenceEndpoint.enabled.is_(True),
        InferenceEndpoint.archived_at.is_(None),
        InferenceEndpoint.configuration["profile"]["placement"].as_string() == "reserved",
    )
    if except_endpoint_id is not None:
        statement = statement.where(InferenceEndpoint.id != except_endpoint_id)
    return {
        identity
        for configuration in connection.scalars(statement)
        for identity in configuration["profile"].get("device_identities", [])
    }


def validate_reservation(session, profile, endpoint_id):
    if getattr(profile, "placement", None) != "reserved":
        return
    from fastapi import HTTPException

    if set(profile.device_identities) & _configured_devices(
        session.connection(), except_endpoint_id=endpoint_id
    ):
        raise HTTPException(409, "At least one device is already reserved for another enabled alias")


def eligible_hardware(session, hardware, *, endpoint_id=None):
    devices = reserved_devices(session, except_endpoint_id=endpoint_id)
    if not devices:
        return hardware
    return {
        **hardware,
        # Unknown UUIDs cannot be safely distinguished from reserved devices.
        "gpus": [
            item
            for item in hardware.get("gpus", [])
            if isinstance(item.get("uuid"), str) and item["uuid"] not in devices
        ],
    }
