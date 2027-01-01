"""TEST #36 bilateral previews and isolated, single-transaction receipt checks.

Only use with a separately verified deployment. inspect reads both burn legs.
setBurn requires expectedTermsHash. retryBurn requires asset, fromBond (bool)
and expectedPending. A matched retry may leave funds pending. Inspect pending
and sent again before any new decision. Delivery means a transfer to the fixed
sink. It says nothing about a token's total supply.

Caller must independently bind input, signer, intent, history and finality.
A match checks effects at the end of a block. A mismatch calls for independent
reconciliation. Never automatically repeat an uncertain action.
"""

from ravenport.port import ZERO, A, U, call, raw

from .listing import verify_listing
from .planner import plan
from .protocol import (
    CORE,
    FIELDS,
    ORDER,
    TERMS,
    terms_hash,
    exposure_hash,
    phase_at,
    empty_proposal,
)
from .receipts import accepted, confirm_acceptance, confirm_effect, created

__all__ = [
    "A",
    "U",
    "ZERO",
    "call",
    "raw",
    "CORE",
    "FIELDS",
    "ORDER",
    "TERMS",
    "terms_hash",
    "exposure_hash",
    "phase_at",
    "empty_proposal",
    "plan",
    "verify_listing",
    "accepted",
    "confirm_acceptance",
    "confirm_effect",
    "created",
]
