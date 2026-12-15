import asyncio

from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from cmnc_classroom_service import api
from cmnc_classroom_service.db import Base
from cmnc_classroom_service.models import Classroom
from cmnc_classroom_service.schemas import ClassroomCameraCreate, ClassroomCameraUpdate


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
        finally:
            await engine.dispose()

    asyncio.run(run())
