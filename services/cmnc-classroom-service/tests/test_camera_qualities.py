import asyncio

from fastapi import HTTPException
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from cmnc_classroom_service import api
from cmnc_classroom_service.db import Base
from cmnc_classroom_service.models import Classroom
from cmnc_classroom_service.schemas import ClassroomCameraCreate, ClassroomCameraOrder, ClassroomCameraUpdate


def test_onvif_middle_quality_is_saved_and_served():
    async def run():
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        quality = "mid_0123456789ab"
        middle_url = "rtsp://camera.local/middle"
        metadata = {"profiles": {quality: {"rtsp_url": middle_url}}}
        try:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            async with AsyncSession(engine) as session:
                session.add(Classroom(id=1, name="Room", subnet_cidr="192.168.10.0/24"))
                await session.commit()
                camera = await api.create_classroom_camera(
                    1,
                    ClassroomCameraCreate(
                        name="Camera", onvif=metadata, default_quality=quality,
                        rtsp_main_stream="rtsp://camera.local/main", rtsp_sub_stream="rtsp://camera.local/sub",
                    ),
                    session,
                )
                assert camera.default_quality == quality
                source = await api.get_classroom_camera_source(1, camera.id, quality, session)
                assert source.rtsp_url == middle_url
                changed = await api.update_classroom_camera(
                    1, camera.id, ClassroomCameraUpdate(onvif=None), session,
                )
                assert changed.default_quality == "sub"
                snapshot, = await api.get_classroom_cameras(1, session)
                with pytest.raises(HTTPException) as conflict:
                    await api.update_classroom_camera(
                        1, camera.id, ClassroomCameraUpdate(
                            expected_updated_at=snapshot.updated_at.replace(year=2001), onvif=metadata,
                        ), session,
                    )
                assert conflict.value.status_code == 409
        finally:
            await engine.dispose()

    asyncio.run(run())


def test_camera_order_swaps_existing_positions_and_appends_new_camera():
    async def run():
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        try:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            async with AsyncSession(engine) as session:
                session.add(Classroom(id=1, name="Room", subnet_cidr="192.0.2.0/24"))
                await session.commit()
                first = await api.create_classroom_camera(
                    1, ClassroomCameraCreate(name="First", sort_order=40, is_enabled=False), session,
                )
                second = await api.create_classroom_camera(
                    1, ClassroomCameraCreate(name="Second", is_enabled=False), session,
                )
                assert second.sort_order > first.sort_order

                with pytest.raises(HTTPException) as stale:
                    await api.reorder_classroom_cameras(1, ClassroomCameraOrder(camera_ids=[first.id]), session)
                assert stale.value.status_code == 409

                await api.reorder_classroom_cameras(
                    1, ClassroomCameraOrder(camera_ids=[second.id, first.id]), session,
                )
                third = await api.create_classroom_camera(
                    1, ClassroomCameraCreate(name="Third", is_enabled=False), session,
                )
                saved = await api.get_classroom_cameras(1, session)
                assert [camera.id for camera in saved] == [second.id, first.id, third.id]
                assert saved[0].sort_order < saved[1].sort_order < saved[2].sort_order
        finally:
            await engine.dispose()

    asyncio.run(run())
