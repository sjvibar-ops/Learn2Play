"""Exercise financial workflow routes with SQLite and a test journal writer."""
from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

import pytest
from sqlalchemy.exc import SQLAlchemyError

from Backend.finance import provider_finance as finance
from Backend.extensions import db
from Backend.database.models import AdminAuditEvent, Appointment, LedgerAccount, LedgerLine, LedgerTransaction, MentorAvailability, Payment, PaymentEvent, User, utcnow


@pytest.fixture
def payment_case(monkeypatch, request):
    from test_payments import PaymentTests

    fixture = PaymentTests(methodName="runTest")
    fixture.setUp()

    def account(kind, currency, provider_id):
        row = LedgerAccount.query.filter_by(kind=kind, currency=currency, provider_id=provider_id).first()
        if not row:
            row = LedgerAccount(kind=kind, currency=currency, provider_id=provider_id)
            db.session.add(row)
            db.session.flush()
        return row.id

    def sqlite_journal(lines, **fields):
        assert len(lines) >= 2 and sum(amount for _, amount in lines) == 0
        if fields["kind"] == "refund":
            decision = db.session.get(AdminAuditEvent, fields["admin_audit_id"])
            assert decision.action == "refund_confirmed"
            assert (decision.target_type, decision.target_id) == ("payment", fields["payment_id"])
        journal = LedgerTransaction(sealed=True, **fields)
        db.session.add(journal)
        db.session.flush()
        for ordinal, (account_id, amount) in enumerate(lines, 1):
            db.session.add(LedgerLine(transaction_id=journal.id, ordinal=ordinal, account_id=account_id,
                                      currency=journal.currency, centavos=amount))
        return journal

    try:
        monkeypatch.setattr(finance, "write_ready", lambda: None)
        monkeypatch.setattr(finance, "_allocation_account", account)
        monkeypatch.setattr(finance, "post_transaction", sqlite_journal)
        if getattr(request, "param", True):
            assert fixture.upload().status_code == 200
            assert fixture.review().status_code == 200
        yield fixture, sqlite_journal
    finally:
        # Discard the in-memory DB. SQLite cannot drop a populated journal
        # table whose immutable transactions reference earlier transactions.
        db.session.remove()
        db.engine.dispose()
        fixture.tearDown()


def allocate(case):
    fixture, journal_writer = case
    event = PaymentEvent.query.filter_by(payment_id=fixture.payment.id, event_type="VERIFIED").one()
    commission, provider = finance.allocate_payment(fixture.payment.amount, "PHP")
    journal = journal_writer(
        kind="allocation", currency="PHP", reason="Test allocation", actor_id=fixture.admin.id,
        payment_id=fixture.payment.id, payment_event_id=event.id, appointment_id=fixture.booking.id,
        provider_id=fixture.provider.id, lines=[
            (finance._allocation_account("payment_clearing", "PHP", None), commission + provider),
            (finance._allocation_account("platform_commission", "PHP", None), -commission),
            (finance._allocation_account("provider_pending", "PHP", fixture.provider.id), -provider),
        ],
    )
    db.session.commit()
    return journal


def record(fixture, action, request_id=None, **fields):
    return fixture.client.post(f"/admin/payments/{fixture.payment.id}/finance/{action}",
                               data={"request_id": request_id or str(uuid4()), **fields})


def payout(fixture, amount, reference, request_id=None):
    return record(fixture, "payout_recorded", request_id, amount=amount, reference=reference,
                  destination="Wallet ending 1234", paid_at="2025-01-01T10:00:00+08:00")


def complete(fixture):
    fixture.booking.status = "completed"
    db.session.commit()


def totals(fixture, journal):
    return finance.balances(journal, fixture.booking, finance.events(fixture.payment.id))


def assert_student_refund_status(fixture, status, explanation):
    fixture.login(fixture.student)
    responses = [
        fixture.client.get(f"/api/payments/bookings/{fixture.booking.id}"),
        fixture.client.get("/api/bookings"),
    ]
    assert all(response.status_code == 200 for response in responses)
    booking = next(row for row in responses[1].json["bookings"] if row["id"] == fixture.booking.id)
    for data in (responses[0].json["payment"], booking):
        assert data["reconciliation_state"] == status
        assert data["reconciliation_explanation"] == explanation
    for response in responses:
        for private in ("request_fingerprint", "Account holder confirmed", "Unexpected external discrepancy", "REF-1"):
            assert private not in response.get_data(as_text=True)
    fixture.login(fixture.provider)
    booking = next(row for row in fixture.client.get("/api/bookings").json["bookings"] if row["id"] == fixture.booking.id)
    assert booking["reconciliation_state"] is None and booking["reconciliation_explanation"] is None
    assert fixture.client.get(f"/api/payments/bookings/{fixture.booking.id}").status_code == 404
    fixture.login(fixture.admin)


def refund(fixture, amount, reference, **fields):
    assert record(fixture, "refund_approved", amount=amount, reason="Approved test refund", **fields).status_code == 303
    decision_id = finance.events(fixture.payment.id)[-1].id
    assert record(fixture, "refund_confirmed", case_id=decision_id, reason="Account holder confirmed").status_code == 409
    assert record(fixture, "refund_recorded", case_id=decision_id, amount=amount, reference=reference).status_code == 303
    assert record(fixture, "refund_confirmed", case_id=decision_id, reason="Account holder confirmed").status_code == 400
    request_id = str(uuid4())
    assert record(fixture, "refund_confirmed", request_id, case_id=decision_id, reason="Account holder confirmed",
                  account_holder_confirmed="yes").status_code == 303
    assert record(fixture, "refund_confirmed", request_id, case_id=decision_id, reason="Account holder confirmed",
                  account_holder_confirmed="yes").status_code == 303
    assert record(fixture, "refund_confirmed", case_id=decision_id, reason="Repeat confirmation").status_code == 409
    return decision_id


@pytest.mark.parametrize("check_failed", [False, True])
def test_finance_readiness_keeps_history_visible_and_blocks_writes(payment_case, monkeypatch, check_failed):
    fixture, _ = payment_case
    journal = allocate(payment_case)
    complete(fixture)
    fixture.login(fixture.admin)
    assert payout(fixture, 4000, "READINESS-HISTORY").status_code == 303
    page_url = f"/admin/payments/finance?payment_id={fixture.payment.id}"
    monkeypatch.setattr(finance, "approval_ready", lambda: True)
    ready = fixture.client.get(page_url).get_data(as_text=True)
    assert "Financial operations are available." in ready
    assert ready.count('<fieldset class="finance-controls">') == 2
    assert "/finance/payout_recorded" in ready and "/finance/refund_approved" in ready

    def unavailable():
        if check_failed:
            raise SQLAlchemyError("Synthetic readiness error")
        return False

    monkeypatch.setattr(finance, "approval_ready", unavailable)
    response = fixture.client.get(page_url)
    assert response.status_code == 200
    page = response.get_data(as_text=True)
    assert "Financial operations are temporarily unavailable." in page
    assert f'href="{page_url}">Check availability again' in page
    assert page.count('<fieldset class="finance-controls" disabled') == 2
    assert "Financial operations are available." not in page
    assert "Synthetic readiness error" not in page
    assert "READINESS-HISTORY" in page
    assert "Payable for this booking: PHP 58.76" in page
    assert "Manual reconciliation and refunds in progress" in page
    assert fixture.payment.reference in page
    if not check_failed:
        # Exercise the real SQLite readiness gate, independent of the form.
        monkeypatch.undo()
        assert payout(fixture, 100, "READINESS-BLOCKED").status_code == 503
        assert record(fixture, "refund_approved", amount=100, reason="Blocked refund").status_code == 503
        assert totals(fixture, journal)["payable"] == 5876
        assert LedgerTransaction.query.filter_by(kind="settlement").count() == 1
        assert [event.action for event in finance.events(fixture.payment.id)] == ["payout_recorded"]

    monkeypatch.setattr(finance, "approval_ready", lambda: True)
    recovered = fixture.client.get(page_url).get_data(as_text=True)
    assert recovered.count('<fieldset class="finance-controls">') == 2
    assert "Financial operations are available." in recovered


def test_payout_requires_completed_allocated_earnings_and_is_private(payment_case):
    fixture, _ = payment_case
    journal = allocate(payment_case)
    assert totals(fixture, journal)["pending"] == 9876
    assert payout(fixture, 4000, "PAY-1").status_code == 409
    complete(fixture)
    assert totals(fixture, journal)["payable"] == 9876
    fixture.login(fixture.provider)
    assert payout(fixture, 4000, "PAY-1").status_code == 403
    fixture.login(fixture.admin)
    nonce = str(uuid4())
    assert payout(fixture, 4000, "PAY-1", nonce).status_code == 303
    assert payout(fixture, 4000, "PAY-1", nonce).status_code == 303
    assert payout(fixture, 4001, "PAY-1", nonce).status_code == 409
    assert payout(fixture, 4000, "PAY-2", nonce).status_code == 409
    assert payout(fixture, 4000, "pay-1").status_code == 409
    assert payout(fixture, 5877, "PAY-2").status_code == 409
    assert totals(fixture, journal)["payable"] == 5876
    assert totals(fixture, journal)["paid"] == 4000
    assert LedgerTransaction.query.filter_by(kind="settlement").count() == 1
    fixture.login(fixture.provider)
    assert b"PAY-1" in fixture.client.get("/provider/earnings").data
    fixture.login(fixture.other)
    assert b"PAY-1" not in fixture.client.get("/provider/earnings").data


@pytest.mark.parametrize("payment_case", [False], indirect=True)
def test_participant_attendance_unlocks_full_provider_payout(payment_case):
    from flask import g

    fixture, _ = payment_case
    student_client = fixture.app.test_client()
    email = "lifecycle-learner@example.test"
    password = "SyntheticFixture1"
    g.pop("_login_user", None)
    assert student_client.post("/api/auth/register", data={
        "name": "Lifecycle Learner", "email": email, "password": password,
        "confirm_password": password, "acknowledged": "true",
    }).status_code == 201
    assert student_client.post("/api/auth/login", json={"email": email, "password": password}).status_code == 200
    fixture.client = student_client
    fixture.student = User.query.filter_by(email=email).one()
    day = (utcnow() + timedelta(days=5)).date()
    db.session.add(MentorAvailability(mentor_id=fixture.provider.id, weekday=day.weekday(),
                                      start_time="09:00", end_time="12:00"))
    db.session.commit()
    created = student_client.post("/api/bookings", json={
        "mentor_id": fixture.provider.id, "role": "mentor", "date": day.isoformat(),
        "time": "10:00", "topic": "Lifecycle test",
    })
    assert created.status_code == 201
    fixture.booking = db.session.get(Appointment, created.json["booking_id"])
    fixture.payment = Payment.query.filter_by(appointment_id=fixture.booking.id).one()
    assert fixture.upload().status_code == 409
    fixture.login(fixture.provider)
    assert student_client.post(f"/api/bookings/{fixture.booking.id}/accept").status_code == 200
    fixture.login(fixture.student)
    assert fixture.upload().status_code == 200
    assert fixture.review().status_code == 200
    journal = allocate(payment_case)

    meeting_url = f"/sessions/{fixture.booking.id}/meeting"
    join_url = f"/api/sessions/{fixture.booking.id}/join"
    fixture.app.config.update(JAAS_APP_ID="fixture-app", JAAS_API_KEY_ID="fixture-key", JAAS_PRIVATE_KEY="fixture-only")
    with patch("Backend.routes.routes.utcnow", return_value=fixture.booking.start_time), patch("Backend.routes.routes.jwt.encode", return_value="synthetic-token"):
        for participant in (fixture.student, fixture.provider):
            fixture.login(participant)
            assert student_client.get(join_url).json["url"] == meeting_url
            assert b"synthetic-token" in student_client.get(meeting_url).data
        fixture.login(fixture.other)
        assert student_client.get(join_url).status_code == 404
        assert student_client.get(meeting_url).status_code == 404
        assert student_client.get(f"/payments/{fixture.payment.id}/receipt").status_code == 404

    fixture.booking.start_time = utcnow() - timedelta(hours=2)
    db.session.commit()

    assert fixture.payment.status == "VERIFIED"
    assert journal.sealed
    assert journal.payment_event_id == PaymentEvent.query.filter_by(
        payment_id=fixture.payment.id, event_type="VERIFIED"
    ).one().id
    allocation_lines = (
        db.session.query(LedgerAccount.kind, LedgerLine.centavos)
        .join(LedgerLine, LedgerLine.account_id == LedgerAccount.id)
        .filter(LedgerLine.transaction_id == journal.id)
        .all()
    )
    assert dict(allocation_lines) == {
        "payment_clearing": 12345, "platform_commission": -2469, "provider_pending": -9876,
    }
    assert totals(fixture, journal) == {
        "pending": 9876, "payable": 0, "paid": 0, "earned": 9876, "available_account": 0,
    }

    booking_url = f"/api/bookings/{fixture.booking.id}"
    fixture.login(fixture.student)
    learner = fixture.client.post(f"{booking_url}/confirm-attendance", json={})
    assert learner.status_code == 200
    assert learner.json["status"] == "accepted"
    assert learner.json["student_confirmed"] and not learner.json["provider_confirmed"]
    assert totals(fixture, journal)["payable"] == 0

    fixture.login(fixture.provider)
    educator = fixture.client.post(f"{booking_url}/complete", json={})
    assert educator.status_code == 200
    assert educator.json["status"] == "completed"
    assert educator.json["student_confirmed"] and educator.json["provider_confirmed"]
    db.session.refresh(fixture.booking)
    assert fixture.booking.status == "completed"
    assert fixture.booking.student_confirmed_at is not None
    assert fixture.booking.provider_confirmed_at is not None
    assert totals(fixture, journal) == {
        "pending": 0, "payable": 9876, "paid": 0, "earned": 9876, "available_account": 0,
    }

    fixture.login(fixture.admin)
    reference = f"FULL-{uuid4().hex}"
    request_id = uuid4()
    assert payout(fixture, 9876, reference, str(request_id)).status_code == 303
    assert payout(fixture, 9876, reference, str(request_id)).status_code == 303
    assert totals(fixture, journal) == {
        "pending": 0, "payable": 0, "paid": 9876, "earned": 9876, "available_account": 0,
    }

    transactions = LedgerTransaction.query.filter_by(payment_id=fixture.payment.id)
    assert transactions.count() == 2
    assert transactions.filter_by(kind="allocation").one().id == journal.id
    settlement = transactions.filter_by(kind="settlement").one()
    assert settlement.sealed
    assert settlement.appointment_id == fixture.booking.id
    assert settlement.provider_id == fixture.provider.id
    assert settlement.original_transaction_id == journal.id
    assert settlement.actor_id == fixture.admin.id

    entry, = finance.events(fixture.payment.id)
    assert settlement.admin_audit_id == entry.id
    assert entry.action == "payout_recorded" and entry.target_id == fixture.payment.id
    assert entry.actor_id == fixture.admin.id and entry.correlation_id == request_id
    assert entry.after["allocation_id"] == journal.id
    assert entry.after["provider_id"] == fixture.provider.id
    assert entry.after["amount"] == 9876 and entry.after["reference"] == reference


def test_refund_before_payout_compensates_original_allocation(payment_case):
    fixture, _ = payment_case
    journal = allocate(payment_case)
    complete(fixture)
    case_id = refund(fixture, 5000, "REF-1")
    assert totals(fixture, journal)["payable"] == 5876
    result = LedgerTransaction.query.filter_by(kind="refund").one()
    assert result.original_transaction_id == journal.id
    case = finance.refund_cases(finance.events(fixture.payment.id))[case_id]
    for event in (case["approved"], case["recorded"], case["confirmed"]):
        assert (event.target_type, event.target_id) == ("payment", fixture.payment.id)
    assert case["confirmed"].related_event_id == case_id
    assert result.admin_audit_id == case["confirmed"].id and result.sealed
    assert sorted(line.centavos for line in LedgerLine.query.filter_by(transaction_id=result.id)) == [-5000, 1000, 4000]
    assert fixture.booking.status == "completed" and fixture.payment.status == "VERIFIED"
    assert record(fixture, "refund_approved", amount=7345, reason="Refund remaining amount").status_code == 303
    case_id = finance.events(fixture.payment.id)[-1].id
    assert record(fixture, "refund_recorded", case_id=case_id, amount=7345, reference="ref-1").status_code == 409
    assert record(fixture, "refund_recorded", case_id=case_id, amount=7345, reference="REF-2").status_code == 303
    assert record(fixture, "refund_confirmed", case_id=case_id, reason="Account holder confirmed",
                  account_holder_confirmed="yes").status_code == 303
    assert totals(fixture, journal)["earned"] == 0
    assert_student_refund_status(fixture, "REFUNDED", "The full external refund was confirmed.")
    assert b"Refund status: REFUNDED" in fixture.client.get(
        f"/admin/payments/finance?payment_id={fixture.payment.id}").data


@pytest.mark.parametrize(("paid", "reversed_share", "manual_share"), [(8000, 1876, 1924), (9876, 0, 3800)])
def test_refund_after_payout_flags_only_paid_share_for_manual_resolution(payment_case, paid, reversed_share, manual_share):
    fixture, _ = payment_case
    journal = allocate(payment_case)
    complete(fixture)
    assert payout(fixture, paid, "PAY-1").status_code == 303
    case_id = refund(fixture, 5000, "REF-1", platform=1200)
    confirmed = finance.refund_cases(finance.events(fixture.payment.id))[case_id]["confirmed"]
    assert confirmed.after["manual_centavos"] == manual_share
    assert confirmed.after["provider_reversed"] == reversed_share
    assert totals(fixture, journal)["paid"] == paid
    assert totals(fixture, journal)["payable"] == 0
    page = f"/admin/payments/finance?payment_id={fixture.payment.id}"
    assert b"requires manual resolution" in fixture.client.get(page).data
    assert record(fixture, "refund_resolved", case_id=case_id, reason="Resolved externally by staff").status_code == 303
    assert b"Refund requires follow-up" not in fixture.client.get(page).data
    assert LedgerTransaction.query.filter_by(kind="refund").count() == 1


def test_sealing_failure_rolls_back_confirmation_and_journal(payment_case, monkeypatch):
    fixture, write_journal = payment_case
    original = allocate(payment_case)
    complete(fixture)
    assert record(fixture, "refund_approved", amount=5000, reason="Approved test refund").status_code == 303
    case_id = finance.events(fixture.payment.id)[-1].id
    assert record(fixture, "refund_recorded", case_id=case_id, amount=5000, reference="REF-1").status_code == 303
    ledger_line_count = LedgerLine.query.count()

    def fail_after_journal_flush(*args, **kwargs):
        write_journal(*args, **kwargs)
        db.session.flush()
        raise SQLAlchemyError("Simulated sealing failure")

    request_id = str(uuid4())
    fields = dict(case_id=case_id, reason="Account holder confirmed", account_holder_confirmed="yes")
    with monkeypatch.context() as patch:
        patch.setattr(finance, "post_transaction", fail_after_journal_flush)
        assert record(fixture, "refund_confirmed", request_id, **fields).status_code == 503
    assert "confirmed" not in finance.refund_cases(finance.events(fixture.payment.id))[case_id]
    assert LedgerTransaction.query.filter_by(kind="refund").count() == 0
    assert LedgerLine.query.count() == ledger_line_count
    assert totals(fixture, original)["pending"] == 9876
    assert record(fixture, "refund_confirmed", request_id, **fields).status_code == 303
    assert record(fixture, "refund_confirmed", request_id, **{**fields, "case_id": case_id + 1}).status_code == 409
    assert LedgerTransaction.query.filter_by(kind="refund", sealed=True).count() == 1


def test_existing_refund_case_can_confirm_without_rewriting_legacy_audit(payment_case, monkeypatch):
    fixture, _ = payment_case
    allocate(payment_case)
    complete(fixture)
    write_audit = finance.audit

    def legacy_audit(*args, **kwargs):
        return write_audit(*args, **{**kwargs, "target_type": "payment_finance"})

    with monkeypatch.context() as patch:
        patch.setattr(finance, "audit", legacy_audit)
        assert record(fixture, "refund_approved", amount=5000, reason="Approved test refund").status_code == 303
    case_id = finance.events(fixture.payment.id)[-1].id
    assert record(fixture, "refund_recorded", case_id=case_id, amount=5000, reference="REF-1").status_code == 303
    assert record(fixture, "refund_confirmed", case_id=case_id, reason="Account holder confirmed",
                  account_holder_confirmed="yes").status_code == 303
    case = finance.refund_cases(finance.events(fixture.payment.id))[case_id]
    assert case["approved"].target_type == case["recorded"].target_type == "payment_finance"
    assert case["recorded"].related_event_id == case_id
    assert case["confirmed"].target_type == "payment"
    assert case["confirmed"].related_event_id is None
    assert case["confirmed"].after["legacy_refund_case_id"] == case_id


def test_historical_verified_payment_is_excluded_and_keeps_history(payment_case):
    fixture, _ = payment_case
    complete(fixture)
    before = PaymentEvent.query.count()
    page = f"/admin/payments/finance?payment_id={fixture.payment.id}"
    assert b"excluded from payout recording" in fixture.client.get(page).data
    assert payout(fixture, 100, "PAY-1").status_code == 409
    assert record(fixture, "legacy_reviewed", reason="Review external payment and payout history").status_code == 303
    assert LedgerTransaction.query.count() == 0
    assert PaymentEvent.query.count() == before
    assert fixture.payment.status == "VERIFIED"


def test_historical_student_status_uses_the_preserved_reconciliation_record(payment_case):
    fixture, _ = payment_case
    fixture.login(fixture.student)
    assert fixture.client.post(f"/api/bookings/{fixture.booking.id}/cancel").status_code == 200
    assert fixture.payment.reconciliation_state == "NEEDS_REVIEW"
    assert_student_refund_status(fixture, "NEEDS_REVIEW", fixture.payment.reconciliation_explanation)


def test_corrections_preserve_history_and_only_current_reference_can_confirm(payment_case):
    fixture, _ = payment_case
    original = allocate(payment_case)
    complete(fixture)
    assert record(fixture, "refund_approved", amount=5000, reason="Approved original amount").status_code == 303
    case_id = finance.events(fixture.payment.id)[-1].id
    correction = dict(case_id=case_id, amount=4000, reason="Corrected amount before sending")
    fixture.login(fixture.provider)
    assert record(fixture, "refund_approval_corrected", **correction).status_code == 403
    fixture.login(fixture.admin)
    assert record(fixture, "refund_approval_corrected", **{**correction, "amount": 12346}).status_code == 409
    assert record(fixture, "refund_approval_corrected", **{**correction, "reason": ""}).status_code == 400
    nonce = str(uuid4())
    for _ in range(2):
        assert record(fixture, "refund_approval_corrected", nonce, **correction).status_code == 303
    assert record(fixture, "refund_recorded", case_id=case_id, amount=5000, reference="REF-OLD").status_code == 409
    assert record(fixture, "refund_recorded", case_id=case_id, amount=4000, reference="REF-OLD").status_code == 303
    previous_id = finance.events(fixture.payment.id)[-1].id
    assert record(fixture, "refund_approval_corrected", **correction).status_code == 409
    assert record(fixture, "refund_reference_corrected", case_id=case_id, reference="REF-NEW",
                  reason="Fixed reference transcription").status_code == 303
    current_id = finance.events(fixture.payment.id)[-1].id
    fields = dict(case_id=case_id, reason="Account holder confirmed", account_holder_confirmed="yes")
    assert record(fixture, "refund_confirmed", expected_record_id=previous_id, **fields).status_code == 409
    assert record(fixture, "refund_confirmed", expected_record_id=current_id, **fields).status_code == 303
    assert record(fixture, "refund_confirmed", expected_record_id=current_id, **fields).status_code == 409
    assert record(fixture, "refund_reference_corrected", case_id=case_id, reference="REF-ANOTHER",
                  reason="Would change a confirmed record").status_code == 409
    case = finance.refund_cases(finance.events(fixture.payment.id))[case_id]
    assert case["approved"].after["amount"] == 5000
    assert case["terms"].after["amount"] == 4000
    assert len(case["corrections"]) == 2
    assert db.session.get(AdminAuditEvent, previous_id).after["reference"] == "REF-OLD"
    assert case["confirmed"].after["reference"] == "REF-NEW"
    journal = LedgerTransaction.query.filter_by(kind="refund").one()
    assert journal.sealed and journal.original_transaction_id == original.id and original.sealed
    assert sorted(line.centavos for line in LedgerLine.query.filter_by(transaction_id=journal.id)) == [-4000, 800, 3200]
    assert record(fixture, "refund_approved", amount=1000, reason="Another refund authorization").status_code == 303
    next_id = finance.events(fixture.payment.id)[-1].id
    for used in ("ref-old", "ref-new"):
        assert record(fixture, "refund_recorded", case_id=next_id, amount=1000, reference=used).status_code == 409


def test_refund_status_drives_both_queues_and_discrepancies_preserve_journal(payment_case):
    fixture, _ = payment_case
    allocate(payment_case)
    fixture.login(fixture.student)
    assert fixture.client.post(f"/api/bookings/{fixture.booking.id}/cancel").status_code == 200
    fixture.login(fixture.admin)
    base = "/admin/payments/reconciliation"
    finance_page = f"/admin/payments/finance?payment_id={fixture.payment.id}"
    reference = fixture.payment.reference.encode()
    review = fixture.client.get(base).data
    assert reference in review and b'<option>REFUND_PENDING</option>' not in review
    assert record(fixture, "refund_approved", amount=5000, reason="Refund cancelled booking").status_code == 303
    case_id = finance.events(fixture.payment.id)[-1].id
    assert b"REFUND_PENDING" in fixture.client.get(finance_page).data
    assert_student_refund_status(fixture, "REFUND_PENDING", "Your refund is awaiting external recording or confirmation.")
    assert reference in fixture.client.get(f"{base}?state=REFUND_PENDING").data
    assert reference not in fixture.client.get(f"{base}?state=REFUNDED").data
    conflict = fixture.client.post(f"/api/admin/payments/{fixture.payment.id}/reconcile",
                                   json={"state": "RETAINED", "expected_version": fixture.payment.reconciliation_version})
    assert conflict.status_code == 409
    assert record(fixture, "refund_recorded", case_id=case_id, amount=5000, reference="REF-1").status_code == 303
    assert b"REFUND_PENDING" in fixture.client.get(finance_page).data
    assert record(fixture, "refund_discrepancy", case_id=case_id, reason="Check account-holder records").status_code == 303
    confirmation = dict(case_id=case_id, reason="Account holder confirmed", account_holder_confirmed="yes")
    assert record(fixture, "refund_confirmed", **confirmation).status_code == 409
    assert reference in fixture.client.get(base).data
    assert record(fixture, "refund_discrepancy_resolved", case_id=case_id, reason="Records independently verified").status_code == 303
    assert record(fixture, "refund_confirmed", **confirmation).status_code == 303
    assert reference not in fixture.client.get(base).data
    archive = fixture.client.get(f"{base}?state=PARTIALLY_REFUNDED").data
    assert reference in archive and b"Booking-end reconciliation: PARTIALLY_REFUNDED" in archive
    assert b'class="payment-reconciliation-form"' not in archive
    assert b"Refund status: PARTIALLY_REFUNDED" in fixture.client.get(finance_page).data
    assert_student_refund_status(fixture, "PARTIALLY_REFUNDED", "A partial external refund was confirmed.")
    assert fixture.payment.reconciliation_state == "NEEDS_REVIEW"
    assert record(fixture, "refund_discrepancy", case_id=case_id, reason="Unexpected external discrepancy").status_code == 303
    assert reference in fixture.client.get(base).data
    assert b"Refund status: REFUND_REVIEW" in fixture.client.get(finance_page).data
    assert_student_refund_status(fixture, "REFUND_REVIEW", "Your refund requires manual financial review.")
    assert LedgerTransaction.query.filter_by(kind="refund", sealed=True).count() == 1


@pytest.mark.parametrize("committed", [True, False])
def test_uncertain_payout_recovers_from_fresh_history(payment_case, monkeypatch, committed):
    fixture, _ = payment_case
    journal = allocate(payment_case)
    complete(fixture)
    payment_id = fixture.payment.id
    request_id = str(uuid4())
    reference = "SYNTHETIC-RECOVERY"
    real_commit = db.session.commit

    def interrupted_commit():
        if committed:
            real_commit()
        raise SQLAlchemyError("private simulated database failure")

    with monkeypatch.context() as scoped:
        scoped.setattr(db.session, "commit", interrupted_commit)
        response = payout(fixture, 4000, reference, request_id)
    assert response.status_code == 503
    assert b"recording result is uncertain" in response.data
    assert b"Do not send the money again" in response.data
    assert b"private simulated" not in response.data
    assert b"Retry recording" not in response.data
    recovery_url = f"/admin/payments/finance?payment_id={payment_id}&recover={request_id}"
    assert recovery_url.replace("&", "&amp;").encode() in response.data
    assert reference.encode() in response.data

    def unavailable_allocation(*args):
        raise SQLAlchemyError("private simulated read failure")

    with monkeypatch.context() as scoped:
        scoped.setattr(finance, "allocation", unavailable_allocation)
        unavailable = fixture.client.get(recovery_url)
    assert unavailable.status_code == 503
    assert b"recording result is uncertain" in unavailable.data
    assert b"No matching payout" not in unavailable.data
    assert b"Payout recorded." not in unavailable.data
    assert b"Retry recording" not in unavailable.data

    assert fixture.client.get(recovery_url.replace(f"payment_id={payment_id}", f"payment_id={payment_id + 1}")).status_code == 404
    fixture.login(fixture.student)
    assert fixture.client.get(recovery_url).status_code == 403
    fixture.login(fixture.admin)

    def assert_records(count, payable):
        assert LedgerTransaction.query.filter_by(payment_id=payment_id, kind="settlement", sealed=True).count() == count
        assert AdminAuditEvent.query.filter_by(action="payout_recorded", target_id=payment_id).count() == count
        assert totals(fixture, journal)["payable"] == payable

    for _ in range(2):
        recovery = fixture.client.get(recovery_url)
        assert recovery.status_code == 200
        assert reference.encode() in recovery.data
        if committed:
            assert b"Payout recorded." in recovery.data
            assert b"Retry recording" not in recovery.data
            assert b"PHP 58.76" in recovery.data
            assert_records(1, 5876)
        else:
            assert b"No matching payout record was found in the fresh read." in recovery.data
            assert b"Retry recording the same payout" in recovery.data
            assert f'value="{request_id}"'.encode() in recovery.data
            assert b"PHP 98.76" in recovery.data
            assert_records(0, 9876)

    retry_url = f"/admin/payments/{payment_id}/finance/payout_recorded?recover={request_id}"
    fields = dict(request_id=request_id, amount="4000", reference=reference,
                  destination="Wallet ending 1234", paid_at="2025-01-01T10:00:00+08:00")
    fixture.app.config["WTF_CSRF_ENABLED"] = True
    assert fixture.client.post(retry_url, data=fields).status_code == 400
    fixture.app.config["WTF_CSRF_ENABLED"] = False
    assert fixture.client.post(retry_url, data={**fields, "amount": "4001"}).status_code == 409
    assert fixture.client.post(retry_url, data={**fields, "reference": "DIFFERENT"}).status_code == 409
    assert fixture.client.post(retry_url, data=fields).status_code == 303
    assert fixture.client.post(retry_url, data=fields).status_code == 303
    assert payout(fixture, 4000, reference).status_code == 409
    assert_records(1, 5876)
