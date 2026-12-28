from decimal import Decimal
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from app.database.connection import set_tx_scope


class InsufficientStockError(Exception):
    pass


async def checkout_sale(
    db: AsyncSession,
    *,
    role_code: str,
    branch_id: int,
    cashier_id: int,
    invoice_number: str,
    customer_name: str | None,
    notes: str | None,
    items: list[dict],  # [{"product_id": int, "quantity": int}]
) -> dict:
    if not items:
        raise ValueError("Item penjualan tidak boleh kosong")

    # Anti-deadlock: kunci baris inventories dengan urutan product_id yang konsisten
    ordered_items = sorted(items, key=lambda x: x["product_id"])

    async with db.begin():
        await set_tx_scope(db, role_code=role_code, branch_id=branch_id)

        sale_row = (
            await db.execute(
                text(
                    """
                    INSERT INTO sales (
                        invoice_number, branch_id, cashier_id, customer_name,
                        total_amount, status, notes
                    )
                    VALUES (
                        :invoice_number, :branch_id, :cashier_id, :customer_name,
                        0, 'COMPLETED', :notes
                    )
                    RETURNING id
                    """
                ),
                {
                    "invoice_number": invoice_number,
                    "branch_id": branch_id,
                    "cashier_id": cashier_id,
                    "customer_name": customer_name,
                    "notes": notes,
                },
            )
        ).mappings().one()
        sale_id = sale_row["id"]

        total_amount = Decimal("0.00")

        for item in ordered_items:
            product_id = item["product_id"]
            qty = item["quantity"]
            if qty <= 0:
                raise ValueError("Quantity harus lebih dari 0")

            prod = (
                await db.execute(
                    text(
                        """
                        SELECT selling_price, cost_price, is_active
                        FROM products
                        WHERE id = :product_id
                        """
                    ),
                    {"product_id": product_id},
                )
            ).mappings().first()
            if not prod or not prod["is_active"]:
                raise ValueError(f"Produk {product_id} tidak ditemukan atau nonaktif")

            inv = (
                await db.execute(
                    text(
                        """
                        UPDATE inventories
                        SET quantity = quantity - :qty,
                            updated_at = NOW()
                        WHERE product_id = :product_id
                          AND branch_id = :branch_id
                          AND quantity >= :qty
                        RETURNING (quantity + :qty) AS stock_before, quantity AS stock_after
                        """
                    ),
                    {"product_id": product_id, "branch_id": branch_id, "qty": qty},
                )
            ).mappings().first()
            if not inv:
                raise InsufficientStockError(f"Stok tidak mencukupi untuk product_id={product_id}")

            unit_price = Decimal(str(prod["selling_price"]))
            unit_cost = Decimal(str(prod["cost_price"]))
            subtotal = unit_price * qty
            total_amount += subtotal

            sale_item = (
                await db.execute(
                    text(
                        """
                        INSERT INTO sale_items (
                            sale_id, product_id, quantity, unit_price, unit_cost, subtotal
                        )
                        VALUES (
                            :sale_id, :product_id, :quantity, :unit_price, :unit_cost, :subtotal
                        )
                        RETURNING id
                        """
                    ),
                    {
                        "sale_id": sale_id,
                        "product_id": product_id,
                        "quantity": qty,
                        "unit_price": unit_price,
                        "unit_cost": unit_cost,
                        "subtotal": subtotal,
                    },
                )
            ).mappings().one()

            await db.execute(
                text(
                    """
                    INSERT INTO stock_movements (
                        product_id, branch_id, movement_type, quantity_change,
                        stock_before, stock_after, sale_item_id, notes, created_by
                    )
                    VALUES (
                        :product_id, :branch_id, 'SALE_OUT', :qty_change,
                        :stock_before, :stock_after, :sale_item_id, :notes, :created_by
                    )
                    """
                ),
                {
                    "product_id": product_id,
                    "branch_id": branch_id,
                    "qty_change": -qty,
                    "stock_before": inv["stock_before"],
                    "stock_after": inv["stock_after"],
                    "sale_item_id": sale_item["id"],
                    "notes": f"Penjualan {invoice_number}",
                    "created_by": cashier_id,
                },
            )

        await db.execute(
            text("UPDATE sales SET total_amount = :total, updated_at = NOW() WHERE id = :sale_id"),
            {"total": total_amount, "sale_id": sale_id},
        )

    return {"sale_id": sale_id, "invoice_number": invoice_number, "total_amount": total_amount}