"""Formatos dos dados entregues pelos eventos e pela API."""

from typing import Any, Dict, TypedDict


class VoteEvent(TypedDict):
    """Voto recebido (evento ``vote``)."""

    type: str
    bot_id: str
    bot_name: str
    user_id: str
    username: str
    timestamp: str
    is_test: bool


class BotStats(TypedDict):
    """Estatísticas enviadas (evento ``posted``)."""

    bot_id: str
    server_count: int
    user_count: int
    shard_count: int
    timestamp: int


class ReadyEvent(TypedDict):
    """Evento ``ready``: chave conferida e primeiro envio feito."""

    bot_id: str
    tier: str
    interval_minutes: int


#: Evento ``tier_change`` (``from`` é palavra reservada do Python, por isso a forma funcional)
TierChangeEvent = TypedDict(
    "TierChangeEvent", {"from": str, "to": str, "interval_minutes": int}
)


class BotGateResponse(TypedDict, total=False):
    """Resposta padrão da API (``success``, ``data``, ``message``, ``error``)."""

    success: bool
    data: Any
    message: str
    error: str
    status: int


JsonDict = Dict[str, Any]
