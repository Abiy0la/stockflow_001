from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.connection import get_db
from app.services.transfer_service import (
    TransferStateError,
    create_transfer,
    receive_transfer,
    ship_transfer,
    transition_transfer_status,
)

router = APIRouter(prefix = "/api/v1/transfers", tags = ["transfers"])

class TransferItemIn(BaseModel):
    product_id: int
    quantity: int = Field(gt = 0)

class CreateTransferIn(BaseModel):
    role_code: str = "WAREHOUSE_STAFF"
    actor_branch_id: int | None = None
    user_id: int
    transfer_number: str
    from_branch_id: int
    to_branch_id: int
    notes: str | None = None
    items: list[TransferItemIn] = Field(min_length = 1)

class ShipTransferIn(BaseModel):
    role_code: str = "WAREHOUSE_STAFF"
    actor_branch_id: int | None = None
    user_id: int

class ReceiveTransferIn(BaseModel):
    role_code: str = "WAREHOUSE_STAFF"
    actor_branch_id: int | None = None
    user_id: int
    received_quantities: dict[int, int] = Field(default_factory = dict)
    discrepancy_notes: str | None = None

class TransitionTransferIn(BaseModel):
    role_code: str ="WAREHOUSE_STAFF"
    actor_branch_id: int | None = None
    user_id: int
    target_status: str
    reason: str | None = None

@router.post("")
async def create(payload: CreateTransferIn, db: AsyncSession = Depends(get_db)):
    try:
        transfer_id = await create_transfer(
            db,
            role_code = payload.role_code,
            actor_branch_id=payload.actor_branch_id, 
            user_id = payload.user_id,
            transfer_number = payload.transfer_number,
            from_branch_id = payload.from_branch_id,
            to_branch_id = payload.to_branch_id,
            notes = payload.notes,
            items = [item.model_dump() for item in payload.items]
        )
        return {"transfer_id": transfer_id, "status": "PENDING"}
    except PermissionError as exc:
        raise HTTPException(status_code = 403, detail = str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code = 400, detail = str(exc)) from exc

@router.post("/{transfer_id}/ship")
async def ship(transfer_id: int, payload: ShipTransferIn, db: AsyncSession = Depends(get_db)):
    try:
        await ship_transfer(
            db,
            role_code = payload.role_code,
            actor_branch_id = payload.actor_branch_id,
            user_id = payload.user_id,
            transfer_id = transfer_id,
        )
        return {"transfer_id": transfer_id, "status": "IN_TRANSIT"}
    except TransferStateError as exc:
        raise HTTPException(status_code = 409, detail = str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code = 403, detail = str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code = 400, detail = str(exc)) from exc

@router.post("/{transfer_id}/receive")
async def receive(transfer_id: int, payload: ReceiveTransferIn, db: AsyncSession = Depends(get_db)):
    try:
        await receive_transfer(
            db,
            role_code = payload.role_code,
            actor_branch_id = payload.actor_branch_id,
            user_id = payload.user_id,
            transfer_id = transfer_id,
            received_quantities = payload.received_quantities,
            discrepancy_notes = payload.discrepancy_notes,
        )
        return {"transfer_id": transfer_id, "status": "RECEIVED"}
    except TransferStateError as exc:
        raise HTTPException(status_code = 409, detail = str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code = 403, detail = str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code = 400, detail = str(exc)) from exc

@router.post("/{transfer_id}/transition")
async def transition(transfer_id: int, payload: TransitionTransferIn, db: AsyncSession = Depends(get_db)):
    try:
        await transition_transfer_status(
            db,
            role_code = payload.role_code,
            actor_branch_id=payload.actor_branch_id,
            user_id = payload.user_id,
            transfer_id = transfer_id,
            target_status = payload.target_status,
            reason = payload.reason,
        )
        return {"transfer_id": transfer_id, "status": payload.target_status}
    except TransferStateError as exc:
        raise HTTPException(status_code = 409, detail = str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code = 400, detail = str(exc)) from exc