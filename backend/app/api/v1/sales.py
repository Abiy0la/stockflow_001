from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.connection import get_db
from app.services.sales_service import InsufficientStockError, checkout_sale

router = APIRouter(prefix = "/api/v1/sales", tags = ["sales"])

class SaleItemIn(BaseModel):
    product_id: int
    quantity: int = Field(gt = 0)

class CheckoutSaleIn(BaseModel):
    role_code: str = "CASHIER"
    branch_id: int
    cashier_id: int
    invoice_number: str
    customer_name: str | None = None
    notes: str | None = None
    items: list[SaleItemIn] = Field(min_length = 1)

@router.post("/checkout")
async def checkout(payload: CheckoutSaleIn, db: AsyncSession = Depends(get_db)):
    try:
        return await checkout_sale(
            db,
            role_code=payload.role_code,
            branch_id=payload.branch_id,
            cashier_id=payload.cashier_id,
            invoice_number=payload.invoice_number,
            customer_name=payload.customer_name,
            notes=payload.notes,
            items=[item.model_dump() for item in payload.items],
        )
    except InsufficientStockError as exc:
        raise HTTPException(status_code = 409, detail = str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code = 400, datail = str(exc)) from exc