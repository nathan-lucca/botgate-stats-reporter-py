"""Erros da biblioteca."""

from typing import Any, Dict, Optional

#: Códigos usados no evento "error" (iguais aos da lib JavaScript)
ERROR_CODES = (
    "INVALID_API_KEY",
    "RATE_LIMITED",
    "STATS_FAILED",
    "HEARTBEAT_FAILED",
    "AUTO_CONFIG_FAILED",
    "WEBHOOK_SERVER_FAILED",
    "UNKNOWN",
)


class BotGateError(Exception):
    """Erro entregue no evento ``error``. ``code`` diz o que aconteceu (ex.: ``INVALID_API_KEY``)."""

    def __init__(
        self, code: str, message: str, cause: Optional[BaseException] = None
    ) -> None:
        super().__init__(message)
        self.code = code
        self.cause = cause
        if cause is not None:
            self.__cause__ = cause


class BotGateApiError(Exception):
    """Erro de uma chamada à API da BotGate.

    ``status`` é o código HTTP (``None`` em falha de rede ou tempo esgotado) e ``data`` é o corpo
    devolvido pela API. ``response`` traz os dois juntos (``{"status": ..., "data": ...}``).
    """

    def __init__(
        self, message: str, status: Optional[int] = None, data: Any = None
    ) -> None:
        super().__init__(message)
        self.status = status
        self.data = data
        self.response: Dict[str, Any] = {"status": status, "data": data}
