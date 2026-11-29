import uuid
from collections.abc import Iterable
from decimal import Decimal

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import EntryType, LedgerEntry, User, Wallet, WalletTransfer
from app.schemas import TransferCreate, TransferResponse


async def _lock_wallets(session: AsyncSession, wallet_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, Wallet]:
    """Lock wallet rows in one deterministic (ascending UUID) order so concurrent transfers can't deadlock."""
    wallets = {}
    for wallet_id in sorted(set(wallet_ids), key=str):
        wallet = await session.scalar(
            select(Wallet).where(Wallet.id == wallet_id).with_for_update().execution_options(populate_existing=True)
        )
        if wallet is not None:
            wallets[wallet_id] = wallet
    return wallets


def _post(session: AsyncSession, source: Wallet, destination: Wallet, amount: Decimal, *,
          requested_by: uuid.UUID | None = None, idempotency_key: str | None = None) -> uuid.UUID:
    """Write the transfer and its two ledger legs. Triggers update balances, enforce double entry, and enqueue the outbox event."""
    transfer_id = uuid.uuid4()
    session.add(WalletTransfer(
        id=transfer_id, source_wallet_id=source.id, destination_wallet_id=destination.id, amount=amount,
        currency=source.currency, requested_by=requested_by, idempotency_key=idempotency_key,
    ))
    session.add_all([
        LedgerEntry(transaction_id=transfer_id, wallet_id=source.id, entry_type=EntryType.DEBIT, amount=amount),
        LedgerEntry(transaction_id=transfer_id, wallet_id=destination.id, entry_type=EntryType.CREDIT, amount=amount),
    ])
    return transfer_id


def _response(transfer: WalletTransfer) -> TransferResponse:
    return TransferResponse(
        transfer_id=transfer.id,
        transaction_id=transfer.id,
        source_wallet_id=transfer.source_wallet_id,
        destination_wallet_id=transfer.destination_wallet_id,
        amount=transfer.amount,
        currency=transfer.currency,
    )


async def _existing_transfer(session: AsyncSession, user: User, idempotency_key: str) -> WalletTransfer | None:
    return await session.scalar(
        select(WalletTransfer).where(WalletTransfer.requested_by == user.id, WalletTransfer.idempotency_key == idempotency_key)
    )


def _replay(existing: WalletTransfer, command: TransferCreate) -> TransferResponse:
    same = (
        existing.source_wallet_id == command.source_wallet_id
        and existing.destination_wallet_id == command.destination_wallet_id
        and existing.amount == command.amount
        and existing.currency == command.currency
    )
    if not same:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Idempotency-Key reused with a different request body")
    return _response(existing)


async def wallet_balance(session: AsyncSession, wallet_id: uuid.UUID) -> Decimal:
    """Stored balance (trigger-maintained). Reconciliation checks it against SUM(credits) - SUM(debits)."""
    return Decimal(await session.scalar(select(Wallet.balance).where(Wallet.id == wallet_id)) or 0)


async def execute_transfer(session: AsyncSession, command: TransferCreate, user: User, idempotency_key: str) -> tuple[TransferResponse, bool]:
    """Move funds from one of the user's wallets to any non-system wallet. Returns (response, replayed)."""
    if command.source_wallet_id == command.destination_wallet_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="source and destination must differ")

    try:
        async with session.begin():
            wallets = await _lock_wallets(session, [command.source_wallet_id, command.destination_wallet_id])
            # Checked under the wallet locks, so a concurrent retry on the same wallets waits and then replays.
            existing = await _existing_transfer(session, user, idempotency_key)
            if existing is not None:
                return _replay(existing, command), True

            source = wallets.get(command.source_wallet_id)
            destination = wallets.get(command.destination_wallet_id)
            if source is None or source.owner_id != user.id or destination is None or destination.is_system:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="wallet not found")
            if source.currency != command.currency or destination.currency != command.currency:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="currency mismatch")
            if source.balance < command.amount:
                raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="insufficient funds")

            transfer_id = _post(session, source, destination, command.amount, requested_by=user.id, idempotency_key=idempotency_key)
    except IntegrityError:
        # A concurrent request with the same key (on different wallets) committed first.
        async with session.begin():
            existing = await _existing_transfer(session, user, idempotency_key)
        if existing is None:
            raise
        return _replay(existing, command), True

    return TransferResponse(
        transfer_id=transfer_id,
        transaction_id=transfer_id,
        source_wallet_id=command.source_wallet_id,
        destination_wallet_id=command.destination_wallet_id,
        amount=command.amount,
        currency=command.currency,
    ), False


async def _mint_wallet_id(session: AsyncSession, currency: str) -> uuid.UUID:
    await session.execute(
        insert(Wallet)
        .values(id=uuid.uuid4(), currency=currency, is_system=True)
        .on_conflict_do_nothing(index_elements=["currency"], index_where=Wallet.is_system)
    )
    return await session.scalar(select(Wallet.id).where(Wallet.is_system, Wallet.currency == currency))


async def fund_from_mint(session: AsyncSession, wallet_id: uuid.UUID, amount: Decimal, user: User) -> None:
    """Development funding: a balanced transfer from the currency's system wallet, never a lone credit."""
    async with session.begin():
        currency = await session.scalar(select(Wallet.currency).where(Wallet.id == wallet_id, Wallet.owner_id == user.id))
        if currency is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="wallet not found")
        mint_id = await _mint_wallet_id(session, currency)
        wallets = await _lock_wallets(session, [wallet_id, mint_id])
        _post(session, wallets[mint_id], wallets[wallet_id], amount, requested_by=user.id)
