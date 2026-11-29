import uuid
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


LEDGER_SCALE = Decimal("0.00000001")


def _normalize_currency(value: str) -> str:
    value = value.upper()
    if not (value.isascii() and value.isalpha()):
        raise ValueError("currency must contain three letters")
    return value


class WalletCreate(BaseModel):
    currency: str = Field(min_length=3, max_length=3)

    @field_validator("currency")
    @classmethod
    def normalize_currency(cls, value: str) -> str:
        return _normalize_currency(value)


class WalletResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    currency: str


class UserCreate(BaseModel):
    username: str = Field(min_length=3, max_length=100, pattern=r"^[A-Za-z0-9_.-]+$")
    password: str = Field(min_length=12, max_length=256)


class UserResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    username: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: str


class BalanceResponse(BaseModel):
    wallet_id: uuid.UUID
    currency: str
    balance: Decimal


class TransferCreate(BaseModel):
    source_wallet_id: uuid.UUID
    destination_wallet_id: uuid.UUID
    amount: Decimal = Field(gt=0, max_digits=20, decimal_places=8)
    currency: str = Field(min_length=3, max_length=3)

    @field_validator("currency")
    @classmethod
    def normalize_currency(cls, value: str) -> str:
        return _normalize_currency(value)

    @model_validator(mode="after")
    def _different_wallets(self) -> "TransferCreate":
        if self.source_wallet_id == self.destination_wallet_id:
            raise ValueError("source and destination wallets must differ")
        return self


class TransferResponse(BaseModel):
    transfer_id: uuid.UUID
    transaction_id: uuid.UUID
    source_wallet_id: uuid.UUID
    destination_wallet_id: uuid.UUID
    amount: Decimal
    currency: str

    @field_validator("amount")
    @classmethod
    def _ledger_scale(cls, value: Decimal) -> Decimal:
        # Match NUMERIC(20, 8), so a fresh response and a replay from the database are byte-identical.
        return value.quantize(LEDGER_SCALE)


class ReconciliationResponse(BaseModel):
    ok: bool
    balance_drift: list[dict]
    unbalanced_transactions: list[dict]
