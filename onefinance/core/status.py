"""Central status vocabulary for envelopes and endpoint data.

Two different questions used to share the field name ``status`` with
unrelated value sets:

- the **envelope** status (``success`` / ``error`` / ``dry_run``) says
  whether the call itself worked;
- the **data** status at the top of an endpoint's ``data`` object says how
  complete the answer is: ``ok`` (complete), ``partial`` (usable, with
  named gaps) or ``unavailable`` (nothing usable, with the reason in the
  payload). Some endpoints can only ever answer ``ok``/``partial``; their
  narrower literal is :data:`PartialDataStatusValue`.

Field-level statuses (a deal is ``closed``, a metric is ``unsuitable``, a
catalog entry is ``unavailable_licensing``) are domain vocabulary, not
completeness, and keep their own literals. Where a top-level ``status``
used to carry domain values, the old value now lives in a named sibling
field (``detail_status``, ``catalog_status``, ``wall_status``,
``action_status``) and ``status`` carries the data status.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Literal


class DataStatus(StrEnum):
    """Completeness of an endpoint's top-level ``data`` object."""

    OK = "ok"
    PARTIAL = "partial"
    UNAVAILABLE = "unavailable"


class EnvelopeStatus(StrEnum):
    """Whether the call itself worked; wraps ``data`` or ``error``."""

    SUCCESS = "success"
    ERROR = "error"
    DRY_RUN = "dry_run"


type DataStatusValue = Literal["ok", "partial", "unavailable"]
type PartialDataStatusValue = Literal["ok", "partial"]
type EnvelopeStatusValue = Literal["success", "error", "dry_run"]

DATA_STATUS_VALUES: tuple[str, ...] = tuple(status.value for status in DataStatus)
ENVELOPE_STATUS_VALUES: tuple[str, ...] = tuple(status.value for status in EnvelopeStatus)
