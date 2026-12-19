from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.models import Card, Test, TestAttempt, TestAttemptAnswer, TestDeck, TestQuestion


@dataclass(slots=True)
class TestReportSummary:
    total_attempts: int
    best_score: int | None
    latest_score: int | None


def _auto_test_title() -> str:
    now = datetime.now()
    return f"Test taken @ {now.strftime('%Y-%m-%d %H:%M')}"


def _load_mcq_cards(db: Session, *, deck_ids: list, exclude_card_ids=None):
    stmt = (
        select(Card)
        .where(Card.deck_id.in_(deck_ids), Card.card_type == "mcq")
        .order_by(Card.created_at.asc())
    )
    if exclude_card_ids:
        stmt = stmt.where(Card.id.notin_(list(exclude_card_ids)))
    return db.execute(stmt).scalars().all()


def create_test_from_deck(
    db: Session,
    *,
    deck_id,
    created_by_user_id,
    question_count: int | None = None,
    exclude_card_ids=None,
) -> Test:
    cards = _load_mcq_cards(db, deck_ids=[deck_id], exclude_card_ids=exclude_card_ids)
    if not cards:
        if exclude_card_ids:
            raise ValueError("No new MCQs available for this test.")
        raise ValueError("This deck has no MCQs yet.")

    import random
    random.shuffle(cards)
    selected = cards[:question_count] if question_count else cards

    test = Test(
        deck_id=deck_id,
        created_by_user_id=created_by_user_id,
        title=_auto_test_title(),
        description=None,
        question_count=len(selected),
        is_published=True,
    )
    db.add(test)
    db.flush()
    for pos, card in enumerate(selected, start=1):
        db.add(TestQuestion(test_id=test.id, card_id=card.id, position=pos))
    return test


def create_mock_test(
    db: Session,
    *,
    deck_ids: list,
    created_by_user_id,
    question_count: int | None = None,
    exclude_card_ids=None,
) -> Test:
    """Create a mock test drawing MCQs from one or more decks."""
    unique_deck_ids = list(dict.fromkeys(deck_ids))
    if not unique_deck_ids:
        raise ValueError("Select at least one deck.")

    cards = _load_mcq_cards(
        db, deck_ids=unique_deck_ids, exclude_card_ids=exclude_card_ids
    )
    if not cards:
        if exclude_card_ids:
            raise ValueError("No new MCQs available for this test.")
        raise ValueError("The selected decks have no MCQs yet.")

    import random
    random.shuffle(cards)
    selected = cards[:question_count] if question_count else cards

    now = datetime.now()
    test = Test(
        deck_id=None,
        created_by_user_id=created_by_user_id,
        title=f"Mock Test @ {now.strftime('%Y-%m-%d %H:%M')}",
        description=None,
        question_count=len(selected),
        is_published=True,
    )
    db.add(test)
    db.flush()
    for deck_id in unique_deck_ids:
        db.add(TestDeck(test_id=test.id, deck_id=deck_id))
    for pos, card in enumerate(selected, start=1):
        db.add(TestQuestion(test_id=test.id, card_id=card.id, position=pos))
    return test


def list_mock_tests(db: Session, *, user_id):
    return (
        db.execute(
            select(Test)
            .options(selectinload(Test.test_decks).selectinload(TestDeck.deck))
            .where(Test.deck_id.is_(None), Test.created_by_user_id == user_id)
            .order_by(Test.created_at.desc())
        )
        .scalars()
        .all()
    )


def list_mock_attempts(db: Session, *, user_id):
    return (
        db.execute(
            select(TestAttempt)
            .join(Test, TestAttempt.test_id == Test.id)
            .options(selectinload(TestAttempt.test))
            .where(Test.deck_id.is_(None), TestAttempt.user_id == user_id)
            .order_by(TestAttempt.completed_at.desc())
        )
        .scalars()
        .all()
    )


def list_accessible_tests(db: Session, *, deck_id):
    return (
        db.execute(
            select(Test)
            .options(selectinload(Test.deck))
            .where(Test.deck_id == deck_id, Test.is_published.is_(True))
            .order_by(Test.created_at.desc())
        )
        .scalars()
        .all()
    )


def submit_attempt(
    db: Session,
    *,
    test: Test,
    user_id,
    answers: dict[str, int | None],
    question_ids: list[str] | None = None,
) -> TestAttempt:
    stmt = (
        select(TestQuestion)
        .options(selectinload(TestQuestion.card))
        .where(TestQuestion.test_id == test.id)
        .order_by(TestQuestion.position.asc())
    )
    if question_ids:
        stmt = stmt.where(TestQuestion.id.in_(question_ids))
    questions = db.execute(stmt).scalars().all()
    attempt = TestAttempt(test_id=test.id, user_id=user_id, total_questions=len(questions), score=0)
    db.add(attempt)
    db.flush()

    score = 0
    for question in questions:
        selected = answers.get(str(question.id))
        is_correct = selected == question.card.mcq_answer_index
        if is_correct:
            score += 1
        db.add(
            TestAttemptAnswer(
                attempt_id=attempt.id,
                question_id=question.id,
                selected_option_index=selected,
                is_correct=is_correct,
                notes=question.card.back,
            )
        )
    attempt.score = score
    return attempt


def build_test_report(db: Session, *, attempt_id):
    attempt = db.execute(
        select(TestAttempt)
        .options(
            selectinload(TestAttempt.answers)
            .selectinload(TestAttemptAnswer.question)
            .selectinload(TestQuestion.card),
            selectinload(TestAttempt.test).selectinload(Test.test_decks).selectinload(TestDeck.deck),
            selectinload(TestAttempt.test).selectinload(Test.deck),
        )
        .where(TestAttempt.id == attempt_id)
    ).scalar_one()
    all_attempts = (
        db.execute(
            select(TestAttempt)
            .where(TestAttempt.test_id == attempt.test_id, TestAttempt.user_id == attempt.user_id)
            .order_by(TestAttempt.completed_at.desc())
        )
        .scalars()
        .all()
    )
    summary = TestReportSummary(
        total_attempts=len(all_attempts),
        best_score=max((item.score for item in all_attempts), default=None),
        latest_score=all_attempts[0].score if all_attempts else None,
    )
    return attempt, summary


def user_attempts_for_test(db: Session, *, test_id, user_id):
    return (
        db.execute(
            select(TestAttempt)
            .where(TestAttempt.test_id == test_id, TestAttempt.user_id == user_id)
            .order_by(TestAttempt.completed_at.desc())
        )
        .scalars()
        .all()
    )
