"""Apply a person's approved subjects.yaml to new active records.

Checks are independent of source authority and eligibility. Existing
memories stay readable and may always be retired. Avoid hydrating stubs.
"""
from __future__ import annotations

from .config import SUBJECT_KEY
from .store import StoreError


def approved(store, config):
    if not config["modules"].get("subject-registry") or not config.get(SUBJECT_KEY):
        return None
    from .subject_registry import load

    try:
        registry = load(store)
    except StoreError as exc:
        raise StoreError("subject registry: cannot use approved subjects.yaml (%s)" % exc) from None
    if registry.sha256 != config[SUBJECT_KEY]:
        raise StoreError("subject registry: subjects.yaml differs from the approved digest. "
                         "Restore the approved file or run tendmem subjects check and request a new review.")
    return registry


def check(registry, record):
    if registry is None:
        return
    from .subject_registry import match

    if not record.get("subject"):
        raise StoreError("subject registry: a stub without a subject cannot be checked")
    try:
        match(registry, record["subject"], record.get("type", "semantic"), record["mode"])
    except StoreError:
        # A capture may still contain the subject of a sensitive record.
        raise StoreError("subject registry: subject, type or mode does not match the approved rules") from None


def validate(store, record):
    check(approved(store, store.config), record)


def report_status(store, report):
    if not store.config["modules"].get("subject-registry"):
        return None
    if not store.config.get(SUBJECT_KEY):
        report.warnings.append("subject registry: no subjects.yaml approved. Subjects remain free-form. "
                               "Run tendmem subjects draft to start.")
        return None
    try:
        registry = approved(store, store.config)
    except StoreError as exc:
        report.errors.append(str(exc))
        return None
    report.info.append("subject registry: %d approved rules for new records" % len(registry.rules))
    return registry
