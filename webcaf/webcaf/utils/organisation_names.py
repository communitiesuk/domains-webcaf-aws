"""Shared name comparison and transaction locks for Admin and CSV imports."""

from hashlib import sha256

from django.db import connection
from django.db.transaction import TransactionManagementError


def normalise_organisation_name(name: str) -> str:
    return " ".join(name.split()).casefold()


def lock_organisation_names(names) -> None:
    """Hold destination-name locks until the caller's transaction ends.

    Acquire every name in a batch before taking row locks. Stable, sorted keys
    prevent lock-order inversions; Python's process-randomised hash() cannot be
    used here. Hashing also keeps raw names out of SQL logs.
    """
    if not connection.in_atomic_block:
        raise TransactionManagementError("Organisation name locks require an active transaction.")
    keys = {
        int.from_bytes(sha256(f"webcaf.organisation.name:{name}".encode()).digest()[:8], "big", signed=True)
        for value in names
        if (name := normalise_organisation_name(value))
    }
    with connection.cursor() as cursor:
        for key in sorted(keys):
            # The single-bigint advisory key space is separate from the
            # importer's two-integer serialization lock.
            cursor.execute("SELECT pg_advisory_xact_lock(%s)", [key])
