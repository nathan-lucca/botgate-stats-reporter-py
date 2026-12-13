"""BotGate Stats Reporter: estatísticas, plano e votos do seu bot na BotGate List."""

from ._version import VERSION
from .errors import ERROR_CODES, BotGateApiError, BotGateError
from .models import BotGateResponse, BotStats, ReadyEvent, TierChangeEvent, VoteEvent
from .reporter import EVENTS, BotGateReporter
from .webhook import (
    VoteServer,
    create_vote_server,
    create_webhook_handler,
    generate_webhook_secret,
    is_valid_token,
    process_vote_request,
)

__version__ = VERSION

__all__ = [
    "BotGateReporter",
    "BotGateApiError",
    "BotGateError",
    "ERROR_CODES",
    "EVENTS",
    "VERSION",
    "VoteServer",
    "create_vote_server",
    "create_webhook_handler",
    "generate_webhook_secret",
    "is_valid_token",
    "process_vote_request",
    "BotGateResponse",
    "BotStats",
    "ReadyEvent",
    "TierChangeEvent",
    "VoteEvent",
    "__version__",
]
