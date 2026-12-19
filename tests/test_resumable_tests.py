from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from starlette.datastructures import FormData

from app.api.routers import content
from app.models import TestAttemptAnswer
from app.services.tests import save_attempt_progress, submit_attempt
from tests.test_dashboard_routes import FakeDB, _ScalarResult, make_request, render_body


class SequentialDB(FakeDB):
    def __init__(self, results):
        super().__init__()
        self._results = list(results)

    def execute(self, stmt):
        return _ScalarResult(self._results.pop(0))


def _deck(org_id):
    return SimpleNamespace(
        id=uuid4(),
        is_deleted=False,
        is_global=True,
        organization_id=org_id,
        user_id=uuid4(),
        name="Deck",
    )


def _user(org_id):
    return SimpleNamespace(
        id=uuid4(),
        role="user",
        organization_id=org_id,
        is_test_enabled=True,
    )


def _question(position, answer_index=1):
    return SimpleNamespace(
        id=uuid4(),
        position=position,
        card=SimpleNamespace(
            front=f"Q{position}",
            back=f"Explanation {position}",
            mcq_options=["A", "B", "C", "D"],
            mcq_answer_index=answer_index,
        ),
    )


def test_save_attempt_progress_creates_in_progress_attempt_and_saves_answers():
    org_id = uuid4()
    user = _user(org_id)
    test = SimpleNamespace(id=uuid4())
    q1 = _question(1, answer_index=1)
    q2 = _question(2, answer_index=2)
    db = SequentialDB([[q1, q2], []])

    attempt = save_attempt_progress(
        db,
        test=test,
        user_id=user.id,
        answers={str(q1.id): 1},
    )

    assert attempt.status == "in_progress"
    assert attempt.total_questions == 2
    assert attempt.score == 1
    answers = [item for item in db.added if isinstance(item, TestAttemptAnswer)]
    assert len(answers) == 2
    by_question = {item.question_id: item for item in answers}
    assert by_question[q1.id].selected_option_index == 1
    assert by_question[q1.id].is_correct is True
    assert by_question[q2.id].selected_option_index is None


def test_submit_attempt_finalizes_existing_in_progress_attempt():
    org_id = uuid4()
    user = _user(org_id)
    test = SimpleNamespace(id=uuid4())
    q1 = _question(1, answer_index=1)
    q2 = _question(2, answer_index=2)
    attempt = SimpleNamespace(
        id=uuid4(),
        status="in_progress",
        answers=[],
        score=0,
        total_questions=0,
        started_at=None,
        completed_at=None,
    )
    db = SequentialDB([[q1, q2], [attempt]])

    result = submit_attempt(
        db,
        test=test,
        user_id=user.id,
        answers={str(q1.id): 1, str(q2.id): 2},
        attempt_id=attempt.id,
    )

    assert result is attempt
    assert attempt.status == "completed"
    assert attempt.score == 2
    assert attempt.total_questions == 2
    assert attempt.completed_at is not None
    answers = [item for item in db.added if isinstance(item, TestAttemptAnswer)]
    assert len(answers) == 2
    assert all(item.is_correct for item in answers)


def test_take_test_page_restores_saved_answers_and_attempt_id():
    org_id = uuid4()
    deck = _deck(org_id)
    user = _user(org_id)
    q1 = _question(1, answer_index=1)
    q2 = _question(2, answer_index=2)
    test = SimpleNamespace(
        id=uuid4(),
        title="Test taken @ 2026-12-19 06:00",
        description=None,
        deck=deck,
        test_decks=[],
        questions=[q1, q2],
    )
    attempt = SimpleNamespace(
        id=uuid4(),
        status="in_progress",
        answers=[SimpleNamespace(question_id=q1.id, selected_option_index=1)],
    )
    db = SequentialDB([[test], [attempt]])

    response = content.take_test_page(
        str(test.id), make_request(path=f"/tests/{test.id}"), user=user, db=db
    )

    body = render_body(response)
    assert f'name="attempt_id" value="{attempt.id}"' in body
    assert str(q1.id) in body
    assert "checked" in body
    assert "persistProgress" in body


def test_save_test_progress_route_saves_answers():
    org_id = uuid4()
    deck = _deck(org_id)
    user = _user(org_id)
    test = SimpleNamespace(
        id=uuid4(),
        deck=deck,
        test_decks=[],
        questions=[],
    )
    fake_attempt = SimpleNamespace(id=uuid4())
    db = FakeDB()
    db.execute = lambda stmt: _ScalarResult([test])

    class FakeRequest:
        async def json(self):
            return {
                "attempt_id": str(fake_attempt.id),
                "answers": {"q1": 2},
            }

    with patch.object(
        content, "save_attempt_progress", return_value=fake_attempt
    ) as save_progress:
        response = asyncio.run(
            content.save_test_progress(
                str(test.id), FakeRequest(), user=user, db=db
            )
        )

    assert response == {"ok": True, "attempt_id": str(fake_attempt.id)}
    assert save_progress.call_args.kwargs["answers"] == {"q1": 2}
    assert save_progress.call_args.kwargs["attempt_id"] == str(fake_attempt.id)
    assert db.committed is True


def test_submit_test_passes_attempt_id_to_finalize():
    org_id = uuid4()
    deck = _deck(org_id)
    user = _user(org_id)
    test = SimpleNamespace(id=uuid4(), deck=deck, test_decks=[])
    attempt_id = uuid4()
    question_id = uuid4()
    db = FakeDB()
    db.execute = lambda stmt: _ScalarResult([test])

    class FakeRequest:
        async def form(self):
            return FormData(
                [
                    ("attempt_id", str(attempt_id)),
                    ("question_ids", str(question_id)),
                    (f"question_{question_id}", "1"),
                ]
            )

    captured = {}

    def fake_submit_attempt(db, *, test, user_id, answers, question_ids=None, attempt_id=None):
        captured["attempt_id"] = attempt_id
        captured["answers"] = answers
        return SimpleNamespace(id=uuid4())

    with patch.object(content, "submit_attempt", side_effect=fake_submit_attempt):
        response = asyncio.run(
            content.submit_test(str(test.id), FakeRequest(), user=user, db=db)
        )

    assert response.status_code == 303
    assert captured["attempt_id"] == str(attempt_id)
    assert captured["answers"] == {str(question_id): 1}
    assert db.committed is True


def test_deck_tests_page_shows_pending_attempt_with_indicator_and_resume_link():
    org_id = uuid4()
    deck = _deck(org_id)
    user = SimpleNamespace(
        id=uuid4(),
        role="admin",
        organization_id=org_id,
        is_test_enabled=True,
        organization=SimpleNamespace(is_ai_enabled=False, is_test_enabled=False),
    )
    test = SimpleNamespace(id=uuid4(), title="Test taken @ 2026-12-19 07:00")
    pending_attempt = SimpleNamespace(
        id=uuid4(),
        status="in_progress",
        test_id=test.id,
        total_questions=5,
        score=0,
        started_at=None,
        completed_at=None,
    )
    db = FakeDB(
        {str(deck.id): deck, deck.id: deck},
        execute_results=[SimpleNamespace(id=uuid4())],
    )

    with (
        patch.object(content, "list_accessible_tests", return_value=[test]),
        patch.object(
            content, "user_attempts_for_test", return_value=[pending_attempt]
        ),
    ):
        response = content.deck_tests_page(
            str(deck.id),
            make_request(path=f"/decks/{deck.id}/tests"),
            user=user,
            db=db,
        )

    body = render_body(response)
    assert "In progress" in body
    assert "Resume" in body
    assert f"/tests/{test.id}" in body
    assert "5 questions" in body
    assert f"/attempts/{pending_attempt.id}" not in body


def test_mock_tests_page_shows_pending_attempt_with_indicator_and_resume_link():
    user = _user(uuid4())
    test_id = uuid4()
    pending_attempt = SimpleNamespace(
        id=uuid4(),
        status="in_progress",
        test_id=test_id,
        total_questions=3,
        score=0,
        started_at=None,
        completed_at=None,
        test=SimpleNamespace(title="Mock Test @ 2026-12-19 07:00"),
    )

    class DeckResult:
        def scalars(self):
            return self

        def unique(self):
            return self

        def all(self):
            return []

    db = FakeDB()
    db.execute = lambda stmt: DeckResult()

    with (
        patch(
            "app.services.access.load_browse_deck_query",
            return_value=SimpleNamespace(order_by=lambda *args, **kwargs: SimpleNamespace()),
        ),
        patch.object(content, "list_mock_attempts", return_value=[pending_attempt]),
    ):
        response = content.mock_tests_page(
            make_request(path="/mock-tests"), user=user, db=db
        )

    body = render_body(response)
    assert "In progress" in body
    assert "Resume" in body
    assert f"/tests/{test_id}" in body
    assert "3 questions" in body
    assert f"/attempts/{pending_attempt.id}" not in body


def test_take_test_page_preserves_question_position_order_on_resume():
    org_id = uuid4()
    deck = _deck(org_id)
    user = _user(org_id)
    q_pos2 = _question(2, answer_index=1)
    q_pos1 = _question(1, answer_index=2)
    test = SimpleNamespace(
        id=uuid4(),
        title="Test taken @ 2026-12-19 07:30",
        description=None,
        deck=deck,
        test_decks=[],
        questions=[q_pos2, q_pos1],
    )
    db = SequentialDB([[test], []])

    response = content.take_test_page(
        str(test.id), make_request(path=f"/tests/{test.id}"), user=user, db=db
    )

    body = render_body(response)
    assert body.find("Q1.") < body.find("Q2.")
