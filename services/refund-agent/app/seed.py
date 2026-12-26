"""Idempotent fictional sample seed data covering all M8 refund scenarios.

All names, emails, and phone numbers are strictly fictional. Zero real customer data.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.models import Customer, Order, OrderItem, Refund, RefundAuditLog


async def seed_sample_data(session_factory: async_sessionmaker[AsyncSession]) -> dict[str, int]:
    """Seed fictional customers, orders, items, and refunds idempotently."""
    now = datetime.now(timezone.utc)
    created_customers = 0
    created_orders = 0

    customers = [
        ("CUST-101", "Aarav Mehta", "aarav.mehta@example.com", "+91-9000000101"),
        ("CUST-102", "Diya Sharma", "diya.sharma@example.com", "+91-9000000102"),
        ("CUST-103", "Rohan Iyer", "rohan.iyer@example.com", "+91-9000000103"),
        ("CUST-104", "Ananya Nair", "ananya.nair@example.com", "+91-9000000104"),
        ("CUST-105", "Kabir Verma", "kabir.verma@example.com", "+91-9000000105"),
    ]

    orders_spec = [
        # Eligible recent multi-item delivered order
        ("ORD-1001", "CUST-101", now - timedelta(days=4), "delivered", Decimal("2400.00"), "paid", "delivered", now - timedelta(days=2),
         [("Wireless Earbuds", 1, Decimal("1800.00")), ("USB-C Cable", 2, Decimal("300.00"))]),
        # Window expired (delivered 45 days ago)
        ("ORD-1002", "CUST-101", now - timedelta(days=50), "delivered", Decimal("1800.00"), "paid", "delivered", now - timedelta(days=45),
         [("Mechanical Keyboard", 1, Decimal("1800.00"))]),
        # Partially refunded (500 processed -> 1000 remaining)
        ("ORD-1003", "CUST-101", now - timedelta(days=8), "delivered", Decimal("1500.00"), "paid", "delivered", now - timedelta(days=5),
         [("Ceramic Mug Set", 3, Decimal("500.00"))]),
        # Fully refunded (950 processed -> 0 remaining)
        ("ORD-1004", "CUST-102", now - timedelta(days=7), "delivered", Decimal("950.00"), "refunded", "delivered", now - timedelta(days=4),
         [("Desk Lamp", 1, Decimal("950.00"))]),
        # Cancelled paid order -> eligible per policy
        ("ORD-1005", "CUST-102", now - timedelta(days=3), "cancelled", Decimal("1200.00"), "paid", "cancelled", None,
         [("Running Shoes", 1, Decimal("1200.00"))]),
        # Pending order, pending payment -> ineligible
        ("ORD-1006", "CUST-103", now - timedelta(days=1), "pending", Decimal("750.00"), "pending", "not_delivered", None,
         [("Cotton Hoodie", 1, Decimal("750.00"))]),
        # Payment failed -> ineligible
        ("ORD-1007", "CUST-103", now - timedelta(days=5), "delivered", Decimal("600.00"), "failed", "delivered", now - timedelta(days=3),
         [("Water Bottle", 2, Decimal("300.00"))]),
        # Eligible recent 3-item order
        ("ORD-1008", "CUST-104", now - timedelta(days=3), "delivered", Decimal("3200.00"), "paid", "delivered", now - timedelta(days=1),
         [("Backpack", 1, Decimal("2000.00")), ("Notebook Pack", 2, Decimal("350.00")), ("Pen Set", 1, Decimal("500.00"))]),
        # Existing pending refund -> duplicate prevention scenario
        ("ORD-1009", "CUST-105", now - timedelta(days=4), "delivered", Decimal("890.00"), "paid", "delivered", now - timedelta(days=2),
         [("Phone Stand", 1, Decimal("890.00"))]),
    ]

    refunds_spec = [
        ("REF-SEED-001", "ORD-1003", "CUST-101", Decimal("500.00"), "One mug arrived chipped", "processed", now - timedelta(days=3), now - timedelta(days=2)),
        ("REF-SEED-002", "ORD-1004", "CUST-102", Decimal("950.00"), "Item not as expected", "processed", now - timedelta(days=3), now - timedelta(days=2)),
        ("REF-SEED-003", "ORD-1009", "CUST-105", Decimal("890.00"), "Arrived defective", "pending", now - timedelta(days=1), None),
    ]

    async with session_factory() as session:
        for cid, name, email, phone in customers:
            exists = (await session.execute(select(Customer.id).where(Customer.id == cid))).scalar_one_or_none()
            if exists is None:
                session.add(Customer(id=cid, name=name, email=email, phone=phone, created_at=now - timedelta(days=90)))
                created_customers += 1
        await session.flush()

        for oid, cid, odate, ostatus, total, pstatus, dstatus, delivered_at, items in orders_spec:
            exists = (await session.execute(select(Order.id).where(Order.id == oid))).scalar_one_or_none()
            if exists is None:
                session.add(
                    Order(
                        id=oid,
                        customer_id=cid,
                        order_date=odate,
                        order_status=ostatus,
                        total_amount=total,
                        currency="INR",
                        payment_status=pstatus,
                        delivery_status=dstatus,
                        delivered_at=delivered_at,
                    )
                )
                for pname, qty, uprice in items:
                    session.add(
                        OrderItem(
                            id=uuid.uuid4(),
                            order_id=oid,
                            product_name=pname,
                            quantity=qty,
                            unit_price=uprice,
                            item_status="active",
                        )
                    )
                created_orders += 1
        await session.flush()

        for rid, oid, cid, amt, reason, rstatus, c_at, p_at in refunds_spec:
            exists = (await session.execute(select(Refund.id).where(Refund.id == rid))).scalar_one_or_none()
            if exists is None:
                session.add(
                    Refund(
                        id=rid,
                        order_id=oid,
                        customer_id=cid,
                        refund_amount=amt,
                        refund_reason=reason,
                        refund_status=rstatus,
                        is_simulated=True,
                        created_at=c_at,
                        processed_at=p_at,
                    )
                )
                session.add(
                    RefundAuditLog(
                        id=uuid.uuid4(),
                        refund_id=rid,
                        previous_status=None,
                        new_status="pending",
                        note="Seeded simulated refund request.",
                        actor="seed",
                        created_at=c_at,
                    )
                )
                if rstatus == "processed":
                    session.add(
                        RefundAuditLog(
                            id=uuid.uuid4(),
                            refund_id=rid,
                            previous_status="pending",
                            new_status="processed",
                            note="Seeded simulated processing completed.",
                            actor="seed",
                            created_at=p_at or c_at,
                        )
                    )
        await session.commit()

    return {"customers_created": created_customers, "orders_created": created_orders}


async def _cli() -> None:
    db_url = os.getenv(
        "DATABASE_URL",
        "postgresql+asyncpg://tomato:tomato_dev_password@localhost:5432/tomato_ai",
    )
    engine = create_async_engine(db_url, pool_pre_ping=True)
    sf = async_sessionmaker(engine, expire_on_commit=False)
    try:
        res = await seed_sample_data(sf)
        print(f"Seeded Refund Agent sample data: {res}")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(_cli())
