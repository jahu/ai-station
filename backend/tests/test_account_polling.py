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


def test_scoped_parent_filters_survive_aliases_joins_and_repeated_changes_of_owner(users, session):
    from app.data_access import DataScope, ScopedSession
    from app.db import get_engine
    from app.models import Conversation, Message, RunEvent
    from sqlalchemy import select
    from sqlalchemy.orm import aliased

    admin, alice, bob = users
    first, second = records(alice), records(bob)
    session.add(Message(conversation_id=first[0], run_id=second[2], role="user", content="wrong parent"))
    session.commit()
    msg, ev = aliased(Message), aliased(RunEvent)
    messages = select(msg.run_id).join(Conversation, Conversation.id == msg.conversation_id)
    events = select(ev.run_id).join(Run, Run.id == ev.run_id)
    for owner, expected in [(bob, second), (alice, first), (bob, second)]:
        for scope in (
            DataScope(owner),
            DataScope(admin, administrator=True, inspect_all=True, inspection_owner_id=owner),
        ):
            with ScopedSession(bind=get_engine(), scope=scope) as current:
                assert list(current.scalars(messages)) == [expected[2]]
                assert list(current.scalars(events)) == [expected[2]]
