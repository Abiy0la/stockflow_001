from fastapi import FastAPI

from app.api.v1.sales import router as sales_router
from app.api.v1.transfers import router as transfer_router

app = FastAPI(title = "Stockflow API")

@app.get("/health")
async def health():
    return {"status": "ok"}

app.include_router(sales_router)
app.include_router(transfer_router)