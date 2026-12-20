import pytest
from cmnc_classroom_service.api import DeviceGridEdge, place_device_at_grid_edge
from cmnc_classroom_service.db import Base
from cmnc_classroom_service.models import Classroom, Device
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine


@pytest.mark.asyncio
@pytest.mark.parametrize(("edge", "expected"), [
    ("top", [(2, 1), (2, 2), (3, 1), (1, 1)]),
    ("left", [(1, 2), (1, 3), (2, 2), (1, 1)]),
    ("bottom", [(1, 1), (1, 2), (2, 1), (3, 1)]),
    ("right", [(1, 1), (1, 2), (2, 1), (1, 3)]),
])
async def test_grid_padding_with_occupied_positions(edge, expected):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with AsyncSession(engine) as session:
            session.add(Classroom(id=1, router_id=1, name="Room", subnet_cidr="192.0.2.0/24"))
            await session.flush()
            session.add_all([
                Device(id=index, classroom_id=1, inventory_name=f"PC {index}",
                       mac_address=f"00:11:22:33:44:{index:02X}", is_pinned=True,
                       row_index=row, column_index=column)
                for index, (row, column) in enumerate([(1, 1), (1, 2), (2, 1), (2, 2), (None, None)], 1)
            ])
            await session.commit()

            await place_device_at_grid_edge(1, 4, DeviceGridEdge(edge=edge, lane=1), session)
            coordinates = await session.execute(select(Device.row_index, Device.column_index).order_by(Device.id))
            assert list(coordinates) == [*expected, (None, None)]

            with pytest.raises(HTTPException) as error:
                await place_device_at_grid_edge(1, 4, DeviceGridEdge(edge=edge, lane=99), session)
            assert error.value.status_code == 409
    finally:
        await engine.dispose()
