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
            .where(
                Test.deck_id.is_(None),
                TestAttempt.user_id == user_id,
                TestAttempt.status.in_(["completed", "in_progress"]),
            )
            .order_by(TestAttempt.started_at.desc())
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


def _normalize_selected(value):
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _load_test_questions(db: Session, *, test_id, question_ids=None):
    stmt = (
        select(TestQuestion)
        .options(selectinload(TestQuestion.card))
        .where(TestQuestion.test_id == test_id)
        .order_by(TestQuestion.position.asc())
    )
    if question_ids:
        stmt = stmt.where(TestQuestion.id.in_(question_ids))
    return db.execute(stmt).scalars().all()


def get_in_progress_attempt(db: Session, *, test_id, user_id):
    return (
        db.execute(
            select(TestAttempt)
            .options(selectinload(TestAttempt.answers))
            .where(
                TestAttempt.test_id == test_id,
                TestAttempt.user_id == user_id,
                TestAttempt.status == "in_progress",
            )
            .order_by(TestAttempt.started_at.desc())
        )
        .scalars()
        .first()
    )


def _get_attempt_by_id(db: Session, *, attempt_id, test_id, user_id):
    return (
        db.execute(
            select(TestAttempt)
            .options(selectinload(TestAttempt.answers))
            .where(
                TestAttempt.id == attempt_id,
                TestAttempt.test_id == test_id,
                TestAttempt.user_id == user_id,
            )
        )
        .scalars()
        .first()
    )


def _ensure_attempt_answers(db: Session, *, attempt, questions):
    existing = {answer.question_id: answer for answer in (attempt.answers or [])}
    rows = []
    for question in questions:
        row = existing.get(question.id)
        if row is None:
            row = TestAttemptAnswer(
                attempt_id=attempt.id,
                question_id=question.id,
                selected_option_index=None,
                is_correct=False,
                notes=question.card.back,
            )
            db.add(row)
            existing[question.id] = row
        rows.append((question, row))
    return rows


def save_attempt_progress(
    db: Session,
    *,
    test: Test,
    user_id,
    answers: dict[str, int | None],
    attempt_id=None,
) -> TestAttempt:
    questions = _load_test_questions(db, test_id=test.id)
    attempt = None
    if attempt_id:
        attempt = _get_attempt_by_id(
            db, attempt_id=attempt_id, test_id=test.id, user_id=user_id
        )
        if attempt is None or attempt.status != "in_progress":
            raise ValueError("In-progress attempt not found.")
    else:
        attempt = get_in_progress_attempt(db, test_id=test.id, user_id=user_id)

    if attempt is None:
        now = datetime.utcnow()
        attempt = TestAttempt(
            test_id=test.id,
            user_id=user_id,
            total_questions=len(questions),
            score=0,
            status="in_progress",
            started_at=now,
            completed_at=now,
        )
        db.add(attempt)
        db.flush()

    rows = _ensure_attempt_answers(db, attempt=attempt, questions=questions)
    for question, row in rows:
        key = str(question.id)
        if key not in answers:
            continue
        selected = _normalize_selected(answers.get(key))
        row.selected_option_index = selected
        row.is_correct = (
            selected is not None and selected == question.card.mcq_answer_index
        )
        row.notes = question.card.back
    attempt.total_questions = len(questions)
    attempt.score = sum(1 for _question, row in rows if row.is_correct)
    return attempt


def submit_attempt(
    db: Session,
    *,
    test: Test,
    user_id,
    answers: dict[str, int | None],
    question_ids: list[str] | None = None,
    attempt_id=None,
) -> TestAttempt:
    questions = _load_test_questions(
        db, test_id=test.id, question_ids=question_ids
    )
    attempt = None
    if attempt_id:
        attempt = _get_attempt_by_id(
            db, attempt_id=attempt_id, test_id=test.id, user_id=user_id
        )
        if attempt is None or attempt.status != "in_progress":
            raise ValueError("In-progress attempt not found.")
    else:
        attempt = get_in_progress_attempt(db, test_id=test.id, user_id=user_id)

    if attempt is None:
        now = datetime.utcnow()
        attempt = TestAttempt(
            test_id=test.id,
            user_id=user_id,
            total_questions=len(questions),
            score=0,
            status="in_progress",
            started_at=now,
            completed_at=now,
        )
        db.add(attempt)
        db.flush()

    rows = _ensure_attempt_answers(db, attempt=attempt, questions=questions)
    score = 0
    for question, row in rows:
        selected = _normalize_selected(answers.get(str(question.id)))
        is_correct = selected is not None and selected == question.card.mcq_answer_index
        if is_correct:
            score += 1
        row.selected_option_index = selected
        row.is_correct = is_correct
        row.notes = question.card.back
    attempt.total_questions = len(questions)
    attempt.score = score
    attempt.status = "completed"
    attempt.completed_at = datetime.utcnow()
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
            .where(
                TestAttempt.test_id == attempt.test_id,
                TestAttempt.user_id == attempt.user_id,
                TestAttempt.status == "completed",
            )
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
            .where(
                TestAttempt.test_id == test_id,
                TestAttempt.user_id == user_id,
                TestAttempt.status.in_(["completed", "in_progress"]),
            )
            .order_by(TestAttempt.started_at.desc())
        )
        .scalars()
        .all()
    )
