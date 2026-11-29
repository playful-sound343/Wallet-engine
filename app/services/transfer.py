import uuid
from decimal import Decimal

from fastapi import HTTPException, status
from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import EntryType, LedgerEntry, User, Wallet, WalletTransfer
from app.schemas import TransferCreate, TransferResponse


async def wallet_balance(session: AsyncSession, wallet_id: uuid.UUID) -> Decimal:
    """Balance is derived from the append-only ledger: SUM(credits) - SUM(debits)."""
    signed_amount = case((LedgerEntry.entry_type == EntryType.CREDIT, LedgerEntry.amount), else_=-LedgerEntry.amount)
    balance = await session.scalar(select(func.coalesce(func.sum(signed_amount), 0)).where(LedgerEntry.wallet_id == wallet_id))
    return Decimal(balance or 0)


async def execute_transfer(session: AsyncSession, command: TransferCreate, user: User) -> TransferResponse:
    if command.source_wallet_id == command.destination_wallet_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="source and destination must differ")

    async with session.begin():
        # Every transfer locks both rows in the same deterministic order.
        wallet_ids = sorted([command.source_wallet_id, command.destination_wallet_id], key=str)
        wallets = {}
        for wallet_id in wallet_ids:
            wallet = await session.scalar(select(Wallet).where(Wallet.id == wallet_id, Wallet.owner_id == user.id).with_for_update())
            if wallet is not None:
                wallets[wallet_id] = wallet
        if len(wallets) != 2:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="wallet not found")
        source = wallets[command.source_wallet_id]
        destination = wallets[command.destination_wallet_id]
        if source.currency != command.currency or destination.currency != command.currency:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="currency mismatch")

        if await wallet_balance(session, source.id) < command.amount:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="insufficient funds")

        transfer_id = uuid.uuid4()
        session.add(WalletTransfer(id=transfer_id, source_wallet_id=source.id, destination_wallet_id=destination.id, amount=command.amount, currency=command.currency))
        session.add_all([
            LedgerEntry(transaction_id=transfer_id, wallet_id=source.id, entry_type=EntryType.DEBIT, amount=command.amount),
            LedgerEntry(transaction_id=transfer_id, wallet_id=destination.id, entry_type=EntryType.CREDIT, amount=command.amount),
        ])

    return TransferResponse(
        transfer_id=transfer_id,
        transaction_id=transfer_id,
        source_wallet_id=source.id,
        destination_wallet_id=destination.id,
        amount=command.amount,
        currency=command.currency,
    )
