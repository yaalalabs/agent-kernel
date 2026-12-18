"""The data cost management passes around (#954, spec.md "Models")."""

import base64
import json
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, SecretStr, ValidationError, field_validator, model_validator

from ..core.util.pagination import DEFAULT_PAGE_SIZE, clamp_limit


def _as_utc(value: datetime) -> datetime:
    """A naive datetime is read as UTC; an aware one is converted to it."""
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


UTCDateTime = Annotated[datetime, AfterValidator(_as_utc)]


class Budget(BaseModel):
    """A spend limit over a period, both in the gateway's own terms."""

    model_config = ConfigDict(frozen=True)

    max_budget: float = Field(gt=0, description="Spend limit in the gateway's currency")
    duration: str = Field(description="Budget period in the gateway's own format; checked by LLMGateway.validate_duration")


class BudgetChange(BaseModel):
    """What a BudgetChangeAuthorizer is asked about."""

    user_id: str
    budget: Budget
    current: Budget | None = Field(default=None, description="What the gateway holds now, when it can say")


class Attribution(BaseModel):
    """Who and what an LLM call is charged to, built per call."""

    model_config = ConfigDict(frozen=True)

    user_id: str
    session_id: str | None = None
    agent_id: str | None = None
    request_id: str | None = None


class UserKey(BaseModel):
    """What LLMGateway.create_user_key returns. The key never shows in repr or str."""

    key: SecretStr
    alias: str


class KeyRecord(BaseModel):
    """What UserKeyStore holds per user, encrypted as a whole."""

    key: SecretStr
    alias: str
    active: bool = Field(description="False until the gateway has accepted the key")

    def to_plaintext(self) -> bytes:
        """The bytes to encrypt. Pydantic writes a SecretStr as its mask, so the real key is written by hand."""
        return json.dumps({"key": self.key.get_secret_value(), "alias": self.alias, "active": self.active}).encode()

    @classmethod
    def from_plaintext(cls, data: bytes) -> "KeyRecord":
        """Reads back what to_plaintext wrote."""
        return cls.model_validate_json(data)


class UsageQuery(BaseModel):
    """One page of usage, filtered by at least one id, over [start, end) in UTC."""

    user_id: str | None = None
    session_id: str | None = None
    request_id: str | None = None
    start: UTCDateTime = Field(description="UTC, inclusive")
    end: UTCDateTime = Field(description="UTC, exclusive")
    limit: int = Field(default=DEFAULT_PAGE_SIZE, description="Rows per page, clamped to 1..MAX_PAGE_SIZE")
    position: str | None = Field(default=None, description="The adapter's own place in the window; None for the first page")

    @field_validator("limit", mode="before")
    @classmethod
    def _clamp(cls, value: int | str | None) -> int:
        # Runs before Pydantic's int parsing, so a query-string "5" is converted here; int("abc") is a ValidationError.
        return clamp_limit(None if value is None else int(value), DEFAULT_PAGE_SIZE)

    @model_validator(mode="after")
    def _check(self) -> "UsageQuery":
        if not (self.user_id or self.session_id or self.request_id):
            raise ValueError("a usage query needs a user_id, a session_id or a request_id")
        if self.start >= self.end:
            raise ValueError("a usage query's start must be before its end")
        return self


class UsageCursor(BaseModel):
    """Agent Kernel's cursor: the first page's window, and the adapter's position in it."""

    start: UTCDateTime
    end: UTCDateTime
    position: str

    def encode(self) -> str:
        return base64.urlsafe_b64encode(self.model_dump_json().encode()).decode()

    @classmethod
    def decode(cls, cursor: str) -> "UsageCursor":
        """
        :raises ValueError: If the cursor does not decode and validate.
        """
        try:
            return cls.model_validate_json(base64.urlsafe_b64decode(cursor.encode()))
        except (ValueError, ValidationError) as exc:
            raise ValueError("Invalid usage cursor") from exc


class ModelUsage(BaseModel):
    """One model call as the gateway recorded it."""

    user_id: str | None = None
    session_id: str | None = None
    agent_id: str | None = None
    request_id: str | None = None
    model: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    cached_input_tokens: int | None = None
    cost: Decimal | None = Field(default=None, description="None when the gateway did not price the call")
    currency: str
    timestamp: datetime


class UsageReport(BaseModel):
    """One page of usage and its totals. The totals cover the page (design.md decision 11)."""

    query: UsageQuery
    currency: str
    cost: Decimal
    input_tokens: int
    output_tokens: int
    unpriced_requests: int
    rows: list[ModelUsage]
    next_cursor: str | None

    @classmethod
    def from_rows(cls, query: UsageQuery, currency: str, rows: list[ModelUsage], next_position: str | None) -> "UsageReport":
        """The one place totals are summed and a cursor is built; every adapter returns its page through it."""
        next_cursor = UsageCursor(start=query.start, end=query.end, position=next_position).encode() if next_position else None
        return cls(
            query=query,
            currency=currency,
            cost=sum((row.cost for row in rows if row.cost is not None), Decimal(0)),
            input_tokens=sum(row.input_tokens or 0 for row in rows),
            output_tokens=sum(row.output_tokens or 0 for row in rows),
            unpriced_requests=sum(1 for row in rows if row.cost is None),
            rows=rows,
            next_cursor=next_cursor,
        )
