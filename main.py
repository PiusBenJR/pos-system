from datetime import datetime
from typing import List, Optional
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from app.database import get_connection, init_db


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield


app = FastAPI(title="POS & Stoo System API", lifespan=lifespan)


# --- Pydantic Models ---
class ProductCreate(BaseModel):
    category_id: Optional[int] = None
    barcode: Optional[str] = None
    name: str
    product_type: str = "finished_good"
    unit: str = "pcs"
    cost_price: float = Field(ge=0)
    selling_price: float = Field(ge=0)
    stock_qty: float = Field(ge=0, default=0)
    low_stock_alert: float = Field(ge=0, default=5)


class SaleItemInput(BaseModel):
    product_id: int
    quantity: float = Field(gt=0)


class SaleCreate(BaseModel):
    user_id: Optional[int] = 1
    customer_id: Optional[int] = None
    discount: float = Field(ge=0, default=0)
    amount_paid: float = Field(ge=0)
    payment_method: str = "Cash"
    items: List[SaleItemInput]


# --- Routes ---
@app.get("/")
def root():
    return {"status": "ok", "message": "Mfumo wa POS & Stoo unafanya kazi!"}


@app.get("/products")
def list_products():
    conn = get_connection()
    try:
        rows = conn.execute("SELECT * FROM products ORDER BY id DESC").fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


@app.post("/products", status_code=201)
def create_product(payload: ProductCreate):
    conn = get_connection()
    try:
        cur = conn.execute(
            """
            INSERT INTO products (
                category_id, barcode, name, product_type, unit,
                cost_price, selling_price, stock_qty, low_stock_alert
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                payload.category_id,
                payload.barcode,
                payload.name,
                payload.product_type,
                payload.unit,
                payload.cost_price,
                payload.selling_price,
                payload.stock_qty,
                payload.low_stock_alert,
            ),
        )
        conn.commit()
        product = conn.execute(
            "SELECT * FROM products WHERE id = ?", (cur.lastrowid,)
        ).fetchone()
        return dict(product)
    except sqlite3.IntegrityError as exc:
        raise HTTPException(status_code=400, detail=f"Hitilafu ya data: {exc}")
    finally:
        conn.close()


@app.post("/sales", status_code=201)
def create_sale(payload: SaleCreate):
    if not payload.items:
        raise HTTPException(status_code=400, detail="Weka angalau bidhaa moja kwenye mauzo.")

    conn = get_connection()
    try:
        subtotal = 0.0
        prepared_items = []

        # Kagua bidhaa, bei, na stoo kabla ya kuhifadhi mauzo
        for item in payload.items:
            prod = conn.execute(
                "SELECT * FROM products WHERE id = ?", (item.product_id,)
            ).fetchone()
            if not prod:
                raise HTTPException(
                    status_code=404, detail=f"Bidhaa ID {item.product_id} haipo."
                )
            if float(prod["stock_qty"]) < item.quantity:
                raise HTTPException(
                    status_code=400,
                    detail=f"Stoo haitoshi kwa '{prod['name']}' (Iliyopo: {prod['stock_qty']}).",
                )

            unit_price = float(prod["selling_price"])
            cost_price = float(prod["cost_price"])
            line_total = unit_price * item.quantity
            subtotal += line_total
            prepared_items.append((prod["id"], item.quantity, unit_price, cost_price, line_total))

        total_amount = max(subtotal - payload.discount, 0.0)
        receipt_no = f"RCP-{datetime.now().strftime('%Y%m%d%H%M%S')}"

        sale_cur = conn.execute(
            """
            INSERT INTO sales (
                receipt_no, user_id, customer_id, subtotal,
                discount, total_amount, amount_paid, payment_method
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                receipt_no,
                payload.user_id,
                payload.customer_id,
                subtotal,
                payload.discount,
                total_amount,
                payload.amount_paid,
                payload.payment_method,
            ),
        )
        sale_id = sale_cur.lastrowid

        for prod_id, qty, unit_price, cost_price, line_total in prepared_items:
            conn.execute(
                """
                INSERT INTO sale_items (
                    sale_id, product_id, quantity, unit_price, cost_price_at_sale, line_total
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (sale_id, prod_id, qty, unit_price, cost_price, line_total),
            )
            conn.execute(
                "UPDATE products SET stock_qty = stock_qty - ? WHERE id = ?",
                (qty, prod_id),
            )

        conn.commit()
        return {
            "sale_id": sale_id,
            "receipt_no": receipt_no,
            "subtotal": subtotal,
            "discount": payload.discount,
            "total_amount": total_amount,
            "amount_paid": payload.amount_paid,
            "change": max(payload.amount_paid - total_amount, 0.0),
        }
    except HTTPException:
        conn.rollback()
        raise
    finally:
        conn.close()