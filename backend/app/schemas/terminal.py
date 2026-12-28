from datetime import datetime
from typing import Any

from pydantic import BaseModel


class OperationStatusResponse(BaseModel):
    operation_id: str
    operation: str
    status: str
    message: str | None
    data: dict[str, Any]
    requested_at: datetime
    completed_at: datetime | None
