"""Long-running owner-scoped polls must not accumulate ORM loader state."""

from app.models import Run
from sqlalchemy import inspect
from test_private_data_access import records, scoped
from test_private_data_access import users as users


def test_repeated_refresh_does_not_accumulate_inherited_owner_policies(users):
    _, alice, _ = users
    identifiers = records(alice)
    with scoped(alice) as session:
        run = session.get(Run, identifiers[2])
        initial = len(inspect(run).load_options)
        assert initial
        for _ in range(12):
            session.refresh(run)
            session.refresh(run.task, ["metadata_json"])
            session.commit()
            assert len(inspect(run).load_options) <= initial, "Owner policies grow on each refresh"


def test_repeated_scope_reuses_only_query_options_and_keeps_owners_separate(users):
    from app.data_access import DataScope, _owner_options
    from sqlalchemy import select

    _, alice, bob = users
    first, second = records(alice), records(bob)
    options = _owner_options(DataScope(alice))
    for owner, expected in [(alice, first), (bob, second), (alice, first)]:
        with scoped(owner) as session:
            assert list(session.scalars(select(Run.id))) == [expected[2]]
    assert _owner_options(DataScope(alice)) is options
    assert _owner_options(DataScope(alice, session_id="other")) is not options
