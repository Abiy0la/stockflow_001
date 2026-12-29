import asyncio
import uuid
import pytest
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError

from app.database.connection import AsyncSessionLocal, set_tx_scope
from app.services.sales_service import InsufficientStockError, checkout_sale
from app.services.transfer_service import (
    TransferStateError,
    create_transfer,
    receive_transfer,
    ship_transfer,
    transition_transfer_status,
)


@pytest.mark.asyncio
async def test_rls_branch_isolation_and_append_only():
    async with AsyncSessionLocal() as db:
        async with db.begin():
            await set_tx_scope(db, role_code = "OWNER", branch_id = None)
            with pytest.raises(ProgrammingError, match = "permission denied"):
                await db.execute(
                    text("UPDATE stock_movements SET notes = 'tamper-test' WHERE id = 1")
                )

        async with db.begin():
            await set_tx_scope(db, role_code = "OWNER", branch_id = None)
            with pytest.raises(ProgrammingError, match = "permission denied"):
                await db.execute(
                    text("DELETE FROM stock_movements WHERE id = 1")
                )
                
        async with db.begin():
            await set_tx_scope(db, role_code="CASHIER", branch_id=1)
            rows_b1 = (await db.execute(text("SELECT branch_id FROM inventories"))).mappings().all()
            assert rows_b1
            assert all(r["branch_id"] == 1 for r in rows_b1)

        async with db.begin():
            await set_tx_scope(db, role_code="CASHIER", branch_id=2)
            rows_b2 = (await db.execute(text("SELECT branch_id FROM inventories"))).mappings().all()
            assert all(r["branch_id"] == 2 for r in rows_b2)


@pytest.mark.asyncio
async def test_checkout_concurrency_no_negative_stock():
    run_id = uuid.uuid4().hex[:8]

    async with AsyncSessionLocal() as db:
        async with db.begin():
            await set_tx_scope(db, role_code="OWNER", branch_id=None)
            await db.execute(
                text(
                    """
                    INSERT INTO inventories (product_id, branch_id, quantity, min_stock)
                    VALUES (2, 1, 1, 0)
                    ON CONFLICT (product_id, branch_id) DO UPDATE SET quantity = 1
                    """
                )
            )

    async def _attempt(idx: int):
        async with AsyncSessionLocal() as session:
            return await checkout_sale(
                session,
                role_code="CASHIER",
                branch_id=1,
                cashier_id=2,
                invoice_number=f"CONC-{run_id}-{idx}",
                customer_name=None,
                notes=f"CONC-{run_id}-{idx}",
                items=[{"product_id": 2, "quantity": 1}],
            )

    results = await asyncio.gather(_attempt(1), _attempt(2), return_exceptions=True)
    ok = [r for r in results if not isinstance(r, Exception)]
    errs = [r for r in results if isinstance(r, Exception)]

    assert len(ok) == 1
    assert len(errs) == 1
    assert isinstance(errs[0], InsufficientStockError)

    async with AsyncSessionLocal() as db:
        async with db.begin():
            await set_tx_scope(db, role_code="OWNER", branch_id=None)
            qty = (
                await db.execute(
                    text("SELECT quantity FROM inventories WHERE product_id = 2 AND branch_id = 1")
                )
            ).scalar_one()
            assert qty == 0


@pytest.mark.asyncio
async def test_transfer_state_machine():
    transfer_number = f"TRF-{uuid.uuid4().hex[:10].upper()}"

    async with AsyncSessionLocal() as db:
        tr_id = await create_transfer(
            db,
            role_code="WAREHOUSE_STAFF",
            actor_branch_id=1,
            user_id=3,
            transfer_number=transfer_number,
            from_branch_id=1,
            to_branch_id=2,
            notes="uji state machine",
            items=[{"product_id": 1, "quantity": 1}],
        )

    async with AsyncSessionLocal() as db:
        with pytest.raises(TransferStateError):
            await receive_transfer(
                db,
                role_code="WAREHOUSE_STAFF",
                actor_branch_id=2,
                user_id=4,
                transfer_id=tr_id,
                received_quantities={1: 1},
            )

    async with AsyncSessionLocal() as db:
        await ship_transfer(
            db,
            role_code="WAREHOUSE_STAFF",
            actor_branch_id=1,
            user_id=3,
            transfer_id=tr_id,
        )

    async with AsyncSessionLocal() as db:
        with pytest.raises(TransferStateError):
            await transition_transfer_status(
                db,
                role_code="WAREHOUSE_STAFF",
                actor_branch_id=1,
                user_id=3,
                transfer_id=tr_id,
                target_status="CANCELLED",
            )

    async with AsyncSessionLocal() as db:
        await receive_transfer(
            db,
            role_code="WAREHOUSE_STAFF",
            actor_branch_id=2,
            user_id=4,
            transfer_id=tr_id,
            received_quantities={1: 1},
        )