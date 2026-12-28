from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from app.database.connection import set_tx_scope


class TransferStateError(Exception):
    pass


async def create_transfer(
    db: AsyncSession,
    *,
    role_code: str,
    actor_branch_id: int | None,
    user_id: int,
    transfer_number: str,
    from_branch_id: int,
    to_branch_id: int,
    notes: str | None,
    items: list[dict],  # [{"product_id": int, "quantity": int}]
) -> int:
    if from_branch_id == to_branch_id:
        raise ValueError("Cabang asal dan tujuan tidak boleh sama")
    if role_code not in ("OWNER", "ADMIN") and actor_branch_id not in (from_branch_id, to_branch_id):
        raise PermissionError("User tidak berwenang membuat transfer untuk cabang ini")

    async with db.begin():
        await set_tx_scope(db, role_code=role_code, branch_id=actor_branch_id)

        tr = (
            await db.execute(
                text(
                    """
                    INSERT INTO stock_transfers (
                        transfer_number, from_branch_id, to_branch_id,
                        status, requested_by, notes
                    )
                    VALUES (
                        :transfer_number, :from_branch_id, :to_branch_id,
                        'PENDING', :requested_by, :notes
                    )
                    RETURNING id
                    """
                ),
                {
                    "transfer_number": transfer_number,
                    "from_branch_id": from_branch_id,
                    "to_branch_id": to_branch_id,
                    "requested_by": user_id,
                    "notes": notes,
                },
            )
        ).mappings().one()
        transfer_id = tr["id"]

        for item in sorted(items, key=lambda x: x["product_id"]):
            if item["quantity"] <= 0:
                raise ValueError("Quantity transfer harus > 0")
            await db.execute(
                text(
                    """
                    INSERT INTO stock_transfer_items (transfer_id, product_id, quantity)
                    VALUES (:transfer_id, :product_id, :quantity)
                    """
                ),
                {
                    "transfer_id": transfer_id,
                    "product_id": item["product_id"],
                    "quantity": item["quantity"],
                },
            )

    return transfer_id


async def ship_transfer(
    db: AsyncSession,
    *,
    role_code: str,
    actor_branch_id: int | None,
    user_id: int,
    transfer_id: int,
) -> None:
    async with db.begin():
        await set_tx_scope(db, role_code=role_code, branch_id=actor_branch_id)

        tr = (
            await db.execute(
                text("SELECT * FROM stock_transfers WHERE id = :id FOR UPDATE"),
                {"id": transfer_id},
            )
        ).mappings().first()
        if not tr:
            raise ValueError("Transfer tidak ditemukan")
        if tr["status"] != "PENDING":
            raise TransferStateError(f"Tidak bisa kirim dari status {tr['status']}")
        if role_code not in ("OWNER", "ADMIN") and actor_branch_id != tr["from_branch_id"]:
            raise PermissionError("Hanya cabang asal yang boleh mengirim transfer")

        items = (
            await db.execute(
                text(
                    """
                    SELECT id, product_id, quantity
                    FROM stock_transfer_items
                    WHERE transfer_id = :transfer_id
                    ORDER BY product_id ASC
                    """
                ),
                {"transfer_id": transfer_id},
            )
        ).mappings().all()

        for item in items:
            inv = (
                await db.execute(
                    text(
                        """
                        UPDATE inventories
                        SET quantity = quantity - :qty, updated_at = NOW()
                        WHERE product_id = :product_id
                          AND branch_id = :branch_id
                          AND quantity >= :qty
                        RETURNING (quantity + :qty) AS stock_before, quantity AS stock_after
                        """
                    ),
                    {
                        "product_id": item["product_id"],
                        "branch_id": tr["from_branch_id"],
                        "qty": item["quantity"],
                    },
                )
            ).mappings().first()
            if not inv:
                raise ValueError(f"Stok asal kurang untuk product_id={item['product_id']}")

            await db.execute(
                text(
                    """
                    INSERT INTO stock_movements (
                        product_id, branch_id, movement_type, quantity_change,
                        stock_before, stock_after, stock_transfer_item_id, created_by
                    )
                    VALUES (
                        :product_id, :branch_id, 'TRANSFER_OUT', :qty_change,
                        :stock_before, :stock_after, :transfer_item_id, :created_by
                    )
                    """
                ),
                {
                    "product_id": item["product_id"],
                    "branch_id": tr["from_branch_id"],
                    "qty_change": -item["quantity"],
                    "stock_before": inv["stock_before"],
                    "stock_after": inv["stock_after"],
                    "transfer_item_id": item["id"],
                    "created_by": user_id,
                },
            )

        await db.execute(
            text(
                """
                UPDATE stock_transfers
                SET status = 'IN_TRANSIT', shipped_by = :user_id, shipped_at = NOW(), updated_at = NOW()
                WHERE id = :id
                """
            ),
            {"id": transfer_id, "user_id": user_id},
        )


async def receive_transfer(
    db: AsyncSession,
    *,
    role_code: str,
    actor_branch_id: int | None,
    user_id: int,
    transfer_id: int,
    received_quantities: dict[int, int],  # {product_id: received_qty}
    discrepancy_notes: str | None = None,
) -> None:
    async with db.begin():
        await set_tx_scope(db, role_code=role_code, branch_id=actor_branch_id)

        tr = (
            await db.execute(
                text("SELECT * FROM stock_transfers WHERE id = :id FOR UPDATE"),
                {"id": transfer_id},
            )
        ).mappings().first()
        if not tr:
            raise ValueError("Transfer tidak ditemukan")
        if tr["status"] != "IN_TRANSIT":
            raise TransferStateError(f"Tidak bisa terima dari status {tr['status']}")
        if role_code not in ("OWNER", "ADMIN") and actor_branch_id != tr["to_branch_id"]:
            raise PermissionError("Hanya cabang tujuan yang boleh menerima transfer")

        items = (
            await db.execute(
                text(
                    """
                    SELECT id, product_id, quantity
                    FROM stock_transfer_items
                    WHERE transfer_id = :transfer_id
                    ORDER BY product_id ASC
                    """
                ),
                {"transfer_id": transfer_id},
            )
        ).mappings().all()

        for item in items:
            pid = item["product_id"]
            rec_qty = received_quantities.get(pid, item["quantity"])
            if rec_qty < 0 or rec_qty > item["quantity"]:
                raise ValueError(f"received_quantity tidak valid untuk product_id={pid}")

            await db.execute(
                text(
                    """
                    UPDATE stock_transfer_items
                    SET received_quantity = :rec_qty
                    WHERE id = :id
                    """
                ),
                {"id": item["id"], "rec_qty": rec_qty},
            )

            if rec_qty == 0:
                continue

            cur = (
                await db.execute(
                    text(
                        """
                        SELECT quantity FROM inventories
                        WHERE product_id = :product_id AND branch_id = :branch_id
                        FOR UPDATE
                        """
                    ),
                    {"product_id": pid, "branch_id": tr["to_branch_id"]},
                )
            ).mappings().first()
            stock_before = cur["quantity"] if cur else 0
            stock_after = stock_before + rec_qty

            await db.execute(
                text(
                    """
                    INSERT INTO inventories (product_id, branch_id, quantity, updated_at)
                    VALUES (:product_id, :branch_id, :qty, NOW())
                    ON CONFLICT (product_id, branch_id)
                    DO UPDATE SET quantity = inventories.quantity + EXCLUDED.quantity, updated_at = NOW()
                    """
                ),
                {"product_id": pid, "branch_id": tr["to_branch_id"], "qty": rec_qty},
            )

            await db.execute(
                text(
                    """
                    INSERT INTO stock_movements (
                        product_id, branch_id, movement_type, quantity_change,
                        stock_before, stock_after, stock_transfer_item_id, created_by
                    )
                    VALUES (
                        :product_id, :branch_id, 'TRANSFER_IN', :qty_change,
                        :stock_before, :stock_after, :transfer_item_id, :created_by
                    )
                    """
                ),
                {
                    "product_id": pid,
                    "branch_id": tr["to_branch_id"],
                    "qty_change": rec_qty,
                    "stock_before": stock_before,
                    "stock_after": stock_after,
                    "transfer_item_id": item["id"],
                    "created_by": user_id,
                },
            )

        await db.execute(
            text(
                """
                UPDATE stock_transfers
                SET status = 'RECEIVED',
                    received_by = :user_id,
                    received_at = NOW(),
                    discrepancy_notes = :discrepancy_notes,
                    updated_at = NOW()
                WHERE id = :id
                """
            ),
            {"id": transfer_id, "user_id": user_id, "discrepancy_notes": discrepancy_notes},
        )


async def transition_transfer_status(
    db: AsyncSession,
    *,
    role_code: str,
    actor_branch_id: int | None,
    user_id: int,
    transfer_id: int,
    target_status: str,  # 'CANCELLED' atau 'REJECTED'
    reason: str | None = None,
) -> None:
    if target_status not in ("CANCELLED", "REJECTED"):
        raise TransferStateError(f"Transisi tidak didukung: {target_status}")

    async with db.begin():
        await set_tx_scope(db, role_code=role_code, branch_id=actor_branch_id)

        tr = (
            await db.execute(
                text("SELECT * FROM stock_transfers WHERE id = :id FOR UPDATE"),
                {"id": transfer_id},
            )
        ).mappings().first()
        if not tr:
            raise ValueError("Transfer tidak ditemukan")

        current = tr["status"]
        if target_status == "CANCELLED" and current != "PENDING":
            raise TransferStateError(f"CANCELLED hanya boleh dari PENDING, bukan {current}")
        if target_status == "REJECTED" and current not in ("PENDING", "IN_TRANSIT"):
            raise TransferStateError(f"REJECTED tidak boleh dari {current}")

        if target_status == "CANCELLED":
            await db.execute(
                text(
                    """
                    UPDATE stock_transfers
                    SET status = 'CANCELLED', notes = COALESCE(:reason, notes), updated_at = NOW()
                    WHERE id = :id
                    """
                ),
                {"id": transfer_id, "reason": reason},
            )
        else:
            await db.execute(
                text(
                    """
                    UPDATE stock_transfers
                    SET status = 'REJECTED',
                        rejected_by = :user_id,
                        rejected_at = NOW(),
                        rejection_reason = :reason,
                        updated_at = NOW()
                    WHERE id = :id
                    """
                ),
                {"id": transfer_id, "user_id": user_id, "reason": reason},
            )