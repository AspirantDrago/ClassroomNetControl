import pytest
from cmnc_classroom_service import api
from cmnc_classroom_service.db import Base
from cmnc_classroom_service.models import Classroom
from cmnc_classroom_service.schemas import ClassroomCreate, ClassroomOrder
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine


@pytest.mark.asyncio
async def test_classroom_order_preserves_hidden_slots_and_appends_new_classroom():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with AsyncSession(engine, expire_on_commit=False) as session:
            session.add_all([
                Classroom(id=index, router_id=1, name=f"Room {index}", subnet_cidr=f"192.0.{index}.0/24",
                          display_order=5, is_active=index != 2)
                for index in range(1, 4)
            ])
            await session.commit()

            await api.reorder_classrooms(ClassroomOrder(ids=[3, 1]), session)
            assert [room.id for room in await api.get_classrooms(session, True)] == [3, 2, 1]

            with pytest.raises(HTTPException) as error:
                await api.reorder_classrooms(ClassroomOrder(ids=[1, 2]), session)
            assert error.value.status_code == 409
            await session.rollback()

            new = await api.create_classroom(ClassroomCreate(
                router_id=1, name="New room", subnet_cidr="192.0.4.0/24",
            ), session)
            assert [room.id for room in await api.get_classrooms(session, True)] == [3, 2, 1, new.id]

            await api.reorder_classrooms(ClassroomOrder(ids=[2, 1, 3, new.id], include_inactive=True), session)
            assert [room.id for room in await api.get_classrooms(session, True)] == [2, 1, 3, new.id]
    finally:
        await engine.dispose()
