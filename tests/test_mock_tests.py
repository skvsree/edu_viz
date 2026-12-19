from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from starlette.datastructures import FormData

from app.api.routers import content
from app.models import Test, TestDeck, TestQuestion
from app.services.access import can_access_mock_test
from app.services.tests import create_mock_test
from tests.test_dashboard_routes import FakeDB, _ScalarResult, make_request, render_body


def _deck(org_id, *, user_id=None):
    return SimpleNamespace(
        id=uuid4(),
        is_deleted=False,
        is_global=True,
        organization_id=org_id,
        user_id=user_id or uuid4(),
        name="Deck",
    )


def _user(org_id):
    return SimpleNamespace(
        id=uuid4(),
        role="user",
        organization_id=org_id,
        is_test_enabled=True,
    )


def test_create_mock_test_collects_mcqs_from_multiple_decks():
    org_id = uuid4()
    deck_one = _deck(org_id)
    deck_two = _deck(org_id)
    cards = [
        SimpleNamespace(id=uuid4(), deck_id=deck_one.id, card_type="mcq"),
        SimpleNamespace(id=uuid4(), deck_id=deck_two.id, card_type="mcq"),
        SimpleNamespace(id=uuid4(), deck_id=deck_two.id, card_type="mcq"),
    ]
    db = FakeDB(execute_results=cards)
    user = _user(org_id)

    test = create_mock_test(
        db,
        deck_ids=[deck_one.id, deck_two.id],
        created_by_user_id=user.id,
        question_count=2,
    )

    assert isinstance(test, Test)
    assert test.deck_id is None
    assert test.question_count == 2
    assert test.title.startswith("Mock Test @ ")
    assert len([item for item in db.added if isinstance(item, TestDeck)]) == 2
    assert len([item for item in db.added if isinstance(item, TestQuestion)]) == 2


def test_create_mock_test_rejects_empty_deck_selection():
    db = FakeDB()
    try:
        create_mock_test(
            db,
            deck_ids=[],
            created_by_user_id=uuid4(),
            question_count=10,
        )
    except ValueError as exc:
        assert "at least one deck" in str(exc)
    else:
        raise AssertionError("expected ValueError")


def test_can_access_mock_test_requires_access_to_all_decks():
    org_id = uuid4()
    user = _user(org_id)
    allowed_deck = _deck(org_id)
    blocked_deck = SimpleNamespace(
        id=uuid4(),
        is_deleted=False,
        is_global=False,
        organization_id=uuid4(),
        user_id=uuid4(),
    )
    test = SimpleNamespace(
        test_decks=[
            SimpleNamespace(deck=allowed_deck),
            SimpleNamespace(deck=blocked_deck),
        ]
    )
    assert can_access_mock_test(user, test) is False

    test.test_decks = [SimpleNamespace(deck=allowed_deck)]
    assert can_access_mock_test(user, test) is True


def test_create_mock_test_route_redirects_to_test_page():
    org_id = uuid4()
    deck_one = _deck(org_id)
    deck_two = _deck(org_id)
    user = _user(org_id)
    db = FakeDB({str(deck_one.id): deck_one, str(deck_two.id): deck_two})
    fake_test = SimpleNamespace(id=uuid4())

    with (
        patch("app.services.access.check_test_throttle", return_value=(True, "")),
        patch.object(content, "create_mock_test", return_value=fake_test) as create_mock,
    ):
        response = content.create_mock_test_route(
            deck_ids=[str(deck_one.id), str(deck_two.id)],
            count=25,
            user=user,
            db=db,
        )

    assert response.status_code == 303
    assert f"/tests/{fake_test.id}" in response.headers["location"]
    assert create_mock.call_args.kwargs["question_count"] == 25
    assert db.committed is True


def test_take_test_page_allows_mock_test_with_accessible_decks():
    org_id = uuid4()
    deck = _deck(org_id)
    user = _user(org_id)
    test = SimpleNamespace(
        id=uuid4(),
        title="Mock Test @ 2026-12-18 22:00",
        description=None,
        deck=None,
        test_decks=[SimpleNamespace(deck=deck)],
        questions=[
            SimpleNamespace(
                id=uuid4(),
                position=1,
                card=SimpleNamespace(front="Q1", mcq_options=["A", "B", "C", "D"]),
            )
        ],
    )
    db = FakeDB()

    class Result:
        def scalar_one_or_none(self):
            return test

        def scalars(self):
            return self

        def first(self):
            return None

    db.execute = lambda stmt: Result()
    response = content.take_test_page(
        str(test.id), make_request(path=f"/tests/{test.id}"), user=user, db=db
    )

    body = render_body(response)
    assert "Test in progress" in body
    assert "1 of 1" in body


def test_submit_test_allows_mock_test_with_accessible_decks():
    org_id = uuid4()
    deck = _deck(org_id)
    user = _user(org_id)
    test = SimpleNamespace(
        id=uuid4(),
        deck=None,
        test_decks=[SimpleNamespace(deck=deck)],
    )
    db = FakeDB()

    class Result:
        def scalar_one_or_none(self):
            return test

        def scalars(self):
            return self

        def first(self):
            return None

    db.execute = lambda stmt: Result()
    question_id = uuid4()
    captured: dict[str, object] = {}

    class FakeRequest:
        async def form(self):
            return FormData(
                [
                    ("question_ids", str(question_id)),
                    (f"question_{question_id}", "1"),
                ]
            )

    def fake_submit_attempt(db, *, test, user_id, answers, question_ids=None):
        captured["answers"] = answers
        captured["question_ids"] = question_ids
        return SimpleNamespace(id=uuid4())

    with patch.object(content, "submit_attempt", side_effect=fake_submit_attempt):
        response = asyncio.run(
            content.submit_test(str(test.id), FakeRequest(), user=user, db=db)
        )

    assert response.status_code == 303
    assert captured["answers"] == {str(question_id): 1}
    assert captured["question_ids"] == [str(question_id)]


def test_build_mock_deck_tree_groups_decks_under_folder_hierarchy():
    org_id = uuid4()
    root_folder = SimpleNamespace(id=uuid4(), name="Class VII", parent_id=None)
    child_folder = SimpleNamespace(id=uuid4(), name="Science", parent_id=root_folder.id)
    deck_one = SimpleNamespace(
        id=uuid4(), name="Chapter 1", folder_id=child_folder.id, is_deleted=False,
        is_global=True, organization_id=org_id, user_id=uuid4(),
    )
    deck_two = SimpleNamespace(
        id=uuid4(), name="Chapter 2", folder_id=None, is_deleted=False,
        is_global=True, organization_id=org_id, user_id=uuid4(),
    )
    db = FakeDB({
        root_folder.id: root_folder,
        child_folder.id: child_folder,
    })
    tree = content._build_mock_deck_tree(
        db,
        [
            {"deck": deck_one, "mcq_count": 4},
            {"deck": deck_two, "mcq_count": 2},
        ],
    )

    assert [node["type"] for node in tree] == ["folder", "deck"]
    folder = tree[0]
    assert folder["name"] == "Class VII"
    assert folder["deck_count"] == 1
    assert folder["mcq_count"] == 4
    child = folder["children"][0]
    assert child["type"] == "folder"
    assert child["name"] == "Science"
    assert child["children"][0]["name"] == "Chapter 1"
    assert tree[1]["name"] == "Chapter 2"


def test_create_mock_test_excludes_previous_cards():
    org_id = uuid4()
    deck = _deck(org_id)
    old_card = SimpleNamespace(id=uuid4(), deck_id=deck.id, card_type="mcq")
    new_card = SimpleNamespace(id=uuid4(), deck_id=deck.id, card_type="mcq")

    class FilteringDB(FakeDB):
        def execute(self, stmt):
            if "NOT IN" in str(stmt):
                return _ScalarResult([new_card])
            return _ScalarResult([old_card, new_card])

    db = FilteringDB()
    create_mock_test(
        db,
        deck_ids=[deck.id],
        created_by_user_id=uuid4(),
        question_count=1,
        exclude_card_ids=[old_card.id],
    )

    questions = [item for item in db.added if isinstance(item, TestQuestion)]
    assert len(questions) == 1
    assert questions[0].card_id == new_card.id


def test_retake_mock_test_route_reuses_decks_and_excludes_previous_questions():
    org_id = uuid4()
    deck = _deck(org_id)
    user = _user(org_id)
    previous_card_ids = [uuid4(), uuid4()]
    test = SimpleNamespace(
        id=uuid4(),
        deck_id=None,
        deck=None,
        question_count=2,
        test_decks=[SimpleNamespace(deck=deck)],
    )
    attempt = SimpleNamespace(id=uuid4(), user_id=user.id, test=test)
    fake_new_test = SimpleNamespace(id=uuid4())

    class SequentialDB(FakeDB):
        def __init__(self, results):
            super().__init__()
            self._results = list(results)

        def execute(self, stmt):
            return _ScalarResult(self._results.pop(0))

    db = SequentialDB([[attempt], previous_card_ids])
    with (
        patch("app.services.access.check_test_throttle", return_value=(True, "")),
        patch.object(
            content, "create_mock_test", return_value=fake_new_test
        ) as create_mock,
    ):
        response = content.retake_test_from_report(
            str(attempt.id), user=user, db=db
        )

    assert response.status_code == 303
    assert f"/tests/{fake_new_test.id}" in response.headers["location"]
    kwargs = create_mock.call_args.kwargs
    assert kwargs["deck_ids"] == [deck.id]
    assert kwargs["question_count"] == 2
    assert kwargs["exclude_card_ids"] == previous_card_ids
    assert db.committed is True


def test_attempt_report_page_shows_decks_and_retake_button():
    from datetime import datetime

    org_id = uuid4()
    deck = _deck(org_id)
    user = _user(org_id)
    test = SimpleNamespace(
        id=uuid4(),
        title="Mock Test @ 2026-12-19 05:00",
        deck_id=None,
        deck=None,
        test_decks=[SimpleNamespace(deck=deck)],
    )
    attempt = SimpleNamespace(
        id=uuid4(),
        user_id=user.id,
        test=test,
        score=1,
        total_questions=2,
        completed_at=datetime.now(),
        answers=[],
    )
    summary = SimpleNamespace(total_attempts=1, best_score=1, latest_score=1)

    with patch.object(
        content, "build_test_report", return_value=(attempt, summary)
    ):
        response = content.attempt_report_page(
            str(attempt.id),
            make_request(path=f"/attempts/{attempt.id}"),
            user=user,
            db=FakeDB(),
        )

    body = render_body(response)
    assert "Decks used" in body
    assert deck.name in body
    assert "Take test again" in body
    assert f"/attempts/{attempt.id}/retake" in body
