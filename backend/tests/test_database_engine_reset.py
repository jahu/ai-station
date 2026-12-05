import gc
import weakref

from app.db import control_session_factory, get_engine, reset_engine
from app.models import Setting


def test_reset_engine_releases_disposed_dialect_after_orm_flush():
    dialect = weakref.ref(get_engine().dialect)
    with control_session_factory()() as session:
        session.add(Setting(key="fixture.compilation-cache", value={"synthetic": True}))
        session.commit()
    del session

    reset_engine()
    gc.collect()

    assert dialect() is None, "ORM flush caches retained the discarded database dialect"
