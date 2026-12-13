from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from threading import Barrier
from uuid import uuid4
from unittest.mock import MagicMock, patch

import psycopg
import pytest
from flask_migrate import upgrade
from sqlalchemy import event, text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from Backend import create_app
from Backend.extensions import db, login_manager
from Backend.finance.provider_finance import allocation, balances, events
from Backend.finance.financial_ledger import _allocation_account, post_transaction
from Backend.database.models import AdminAuditEvent, Appointment, LedgerAccount, LedgerLine, LedgerTransaction, Payment, PaymentEvent, User, utcnow
from Backend.finance.payments import record_event
import test_attendance_postgres
from test_payments import PNG


MIGRATIONS = str(Path(__file__).resolve().parents[1] / "migrations")
PARENT = "f78b2c01d4e6"
HEAD = "8c5d2e71a903"


def isolated_app(database, port, login, *, enabled=False):
    harness = test_attendance_postgres.PostgresAttendanceConcurrencyTests
    if port != harness.port:
        raise test_attendance_postgres.RehearsalIdentityError("Unexpected rehearsal port")
    app = create_app({
        "TESTING": True, "WTF_CSRF_ENABLED": False,
        "SQLALCHEMY_DATABASE_URI": f"postgresql+psycopg://{login}@127.0.0.1:{port}/{database}",
        "SQLALCHEMY_ENGINE_OPTIONS": {"connect_args": {"options": "-c lock_timeout=10000 -c statement_timeout=15000"}},
        "PAYMENT_LEDGER_APPROVAL_ENABLED": enabled,
    })
    return harness.guard_app(app, database, login)


def seed_identity(owner):
    with owner.app_context():
        ids = []

        for role, admin in (
            ("Student", False),
            ("Provider", False),
            ("Admin", True),
        ):
            user_id = db.session.execute(
                text("""
                    INSERT INTO users (
                        display_name,
                        email,
                        password_hash,
                        roles_json,
                        is_admin,
                        is_active
                    )
                    VALUES (
                        :display_name,
                        :email,
                        :password_hash,
                        :roles_json,
                        :is_admin,
                        :is_active
                    )
                    RETURNING id
                """),
                {
                    "display_name": role,
                    "email": f"{uuid4().hex}@example.test",
                    "password_hash": "fixture",
                    "roles_json": '["student"]',
                    "is_admin": admin,
                    "is_active": True,
                },
            ).scalar_one()

            ids.append(user_id)

        db.session.commit()
        return tuple(ids)


def seed_payment(owner, identities, *, amount="123.47", currency="PHP", historic=False, reference=None):
    student, provider, admin = identities
    with owner.app_context():
        booking = Appointment(
            student_id=student, provider_id=provider, topic="Isolated allocation test",
            start_time=utcnow(), status="accepted", price=Decimal("123.47"), currency=currency,
            payment_required=True,
        )
        db.session.add(booking)
        db.session.flush()
        payment = Payment(
            appointment_id=booking.id, student_id=student, amount=Decimal(amount), reference=uuid4().hex,
            method="GCash", transaction_reference=reference or uuid4().hex, receipt_path="test/receipt.png",
            submitted_at=utcnow(), submission_revision=1, status="VERIFIED" if historic else "SUBMITTED",
            reviewed_by=admin if historic else None, reviewed_at=utcnow() if historic else None,
        )
        db.session.add(payment)
        db.session.flush()
        record_event(payment, payment.status, "SUBMITTED" if historic else "PENDING", admin if historic else student)
        result = payment.id
        db.session.commit()
        return result


def approve(app, actor, payment, revision=1, action="approve"):
    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = str(actor)
        session["_fresh"] = True
    return client.post(f"/api/admin/payments/{payment}/{action}", json={
        "confirmed": True, "expected_revision": revision, "reason": "Test rejection reason",
    })


@pytest.fixture(scope="module")
def migrated_postgres():
    harness = test_attendance_postgres.PostgresAttendanceConcurrencyTests
    try:
        harness.setUpClass()
    except test_attendance_postgres.unittest.SkipTest as exc:
        pytest.skip(str(exc))
    try:
        # The port and both databases originate in this newly initialized
        # loopback cluster. No configured application URL is consulted.
        with harness.connect_verified("postgres", "l2_attendance_test") as bootstrap:
            for command in (
                "CREATE ROLE phase2_owner LOGIN", "CREATE ROLE phase2_flask LOGIN",
                "CREATE ROLE learn2play_financial_runtime NOLOGIN",
                "CREATE ROLE anon LOGIN", "CREATE ROLE authenticated LOGIN",
                "GRANT learn2play_financial_runtime TO phase2_flask",
                "CREATE DATABASE phase2_cutover OWNER phase2_owner",
                "CREATE DATABASE phase2_fresh OWNER phase2_owner",
            ):
                bootstrap.execute(command)
        owner = isolated_app("phase2_cutover", harness.port, "phase2_owner")
        runtime = isolated_app("phase2_cutover", harness.port, "phase2_flask", enabled=True)
        fresh = isolated_app("phase2_fresh", harness.port, "phase2_owner")
        with fresh.app_context():
            upgrade(directory=MIGRATIONS)
            assert db.session.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == HEAD
            assert db.session.query(LedgerTransaction).count() == 0
            db.session.remove()
            db.engine.dispose()
        with owner.app_context():
            upgrade(directory=MIGRATIONS, revision=PARENT)
        admin_ids = seed_identity(owner)
        pre_cutover = seed_payment(owner, admin_ids)
        historic = seed_payment(owner, admin_ids, historic=True)
        # Even an enabled, authorized request fails closed before the guard
        # has been installed. No verification is staged in the parent schema.
        before_guard = isolated_app("phase2_cutover", harness.port, "phase2_owner", enabled=True)

        # The old parent schema does not contain columns expected by the
        # current User ORM model. Supply a test-only authenticated admin
        # principal so the real admin decorator and approval guard can run.
        with patch.object(
            login_manager,
            "_user_callback",
            lambda user_id: SimpleNamespace(
                id=int(user_id),
                is_authenticated=True,
                is_active=True,
                is_anonymous=False,
                is_admin=True,
            ),
        ):
            response = approve(before_guard, admin_ids[2], pre_cutover)

        assert response.status_code == 503

        with before_guard.app_context():
            db.engine.dispose()
        with owner.app_context():
            upgrade(directory=MIGRATIONS, revision="6d91c4a8e2f0")
            assert db.session.get(Payment, historic).status == "VERIFIED"
            assert db.session.get(Payment, pre_cutover).status == "SUBMITTED"
            db.session.remove()
            upgrade(directory=MIGRATIONS)
            assert db.session.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == HEAD
            assert db.session.get(Payment, historic).status == "VERIFIED"
            assert db.session.get(Payment, pre_cutover).status == "SUBMITTED"
            db.session.remove()
            assert db.session.execute(text("SELECT session_user")).scalar_one() == "phase2_owner"
            assert db.session.query(LedgerTransaction).count() == 0
            # The normal source-table access is an explicit prerequisite.
            for command in (
                "GRANT SELECT ON users, appointments, payments, payment_events TO phase2_flask",
                "GRANT UPDATE ON appointments, payments TO phase2_flask",
                "GRANT INSERT ON payment_events TO phase2_flask",
                "GRANT USAGE ON SEQUENCE payment_events_id_seq TO phase2_flask",
                "CREATE POLICY phase2_test_source_read ON payment_events FOR SELECT TO phase2_flask USING (true)",
                "CREATE POLICY phase2_test_source_insert ON payment_events FOR INSERT TO phase2_flask WITH CHECK (true)",
            ):
                db.session.execute(text(command))
            db.session.commit()
        with runtime.app_context():
            assert db.session.execute(text("SELECT session_user")).scalar_one() == "phase2_flask"
            assert db.session.execute(text("SELECT public.phase2_approval_ready()")).scalar_one()
            assert not db.session.execute(text(
                "SELECT has_table_privilege(current_user, 'ledger_lines', 'UPDATE')"
            )).scalar_one()
        yield owner, runtime, admin_ids, pre_cutover, historic
    finally:
        harness.tearDownClass()


def test_development_catalog_sql_on_migrated_loopback_postgres(migrated_postgres):
    from test_supabase_development_preflight import catalog, diagnostic

    _, runtime, *_ = migrated_postgres
    url = runtime.config["SQLALCHEMY_DATABASE_URI"]
    assert "@127.0.0.1:" in url
    args = SimpleNamespace(expected_host="127.0.0.1", expected_runtime_role="phase2_flask",
                           receipt_bucket="payment-receipts")
    reports = [diagnostic.section(application_schema={}), diagnostic.section(),
               diagnostic.section(), diagnostic.section()]
    schema = (*catalog.migration_graph(), *catalog.local_schema())
    harness = test_attendance_postgres.PostgresAttendanceConcurrencyTests
    with harness.connect_verified("phase2_cutover", "phase2_flask",
                                  row_factory=psycopg.rows.dict_row) as connection:
        # The fixture uses loopback trust and a test database name. Transaction
        # enforcement, remaining identity checks, and all catalog SQL are real.
        cursor_target = SimpleNamespace(pgconn=SimpleNamespace(ssl_in_use=True), execute=connection.execute)
        verify = catalog.verify_identity

        def verify_fixture_identity(identity, expected):
            assert identity["database"] == "phase2_cutover"
            verify(dict(identity, database="postgres"), expected)

        with patch.object(catalog, "verify_identity", side_effect=verify_fixture_identity):
            diagnostic.inspect_target(cursor_target, args, schema, *reports, psycopg.Error)
        assert connection.info.transaction_status == psycopg.pq.TransactionStatus.IDLE
    database, financial, metadata, access = reports
    assert database["migration"]["status"] == "UNVERIFIED"  # Fixture role lacks version-table access.
    assert len(database["application_schema"]) == 24
    assert "social_accounts" in database["application_schema"]
    assert not any("uq_payments_verified_transfer" in finding or "uq_pending_reschedule" in finding
                   for finding in database["unverified"])
    assert financial["runtime_settings"]["default_isolation"] == "read committed"
    assert financial["runtime_settings"]["update_sealed"] is True
    assert all(function["present"] and function["result_matches"] and function["executable"]
               for function in financial["function_signatures"])
    assert diagnostic.summarize(metadata) == "NOT VERIFIED"
    assert diagnostic.summarize(access) == "NOT VERIFIED"


def test_rollback_only_browser_acl_preview(migrated_postgres):
    owner, runtime, *_ = migrated_postgres
    url = owner.config["SQLALCHEMY_DATABASE_URI"].replace("postgresql+psycopg:", "postgresql:", 1)
    assert "@127.0.0.1:" in url and url.endswith("/phase2_cutover")
    draft = Path(MIGRATIONS).parent / "docs" / "staging-promotion-acl-review.sql"
    harness = test_attendance_postgres.PostgresAttendanceConcurrencyTests
    with harness.connect_verified("phase2_cutover", "phase2_owner") as connection:
        # A synthetic direct browser grant must be removed inside the preview.
        connection.execute("GRANT SELECT ON public.users TO anon")
        try:
            assert connection.execute("SELECT has_table_privilege('anon', 'public.users', 'SELECT')").fetchone() == (True,)
            connection.execute(draft.read_text(encoding="ascii"))
            assert connection.info.transaction_status == psycopg.pq.TransactionStatus.IDLE
            assert connection.execute("SELECT has_table_privilege('anon', 'public.users', 'SELECT')").fetchone() == (True,)
        finally:
            connection.rollback()
            connection.execute("REVOKE SELECT ON public.users FROM anon")
    with runtime.app_context():
        assert db.session.execute(text("SELECT public.phase2_approval_ready()")).scalar_one()


def journal_details(owner, payment_id):
    with owner.app_context():
        journal = LedgerTransaction.query.filter_by(payment_id=payment_id).one()
        audit = AdminAuditEvent.query.filter_by(verification_event_id=journal.payment_event_id).one()
        items = db.session.query(LedgerLine, LedgerAccount).join(
            LedgerAccount, LedgerAccount.id == LedgerLine.account_id,
        ).filter(LedgerLine.transaction_id == journal.id).order_by(LedgerLine.ordinal).all()
        return journal.sealed, audit.actor_id, [(account.kind, account.provider_id, line.centavos) for line, account in items]


def assert_unapproved(owner, payment_id):
    with owner.app_context():
        assert db.session.get(Payment, payment_id).status == "SUBMITTED"
        assert not PaymentEvent.query.filter_by(payment_id=payment_id, event_type="VERIFIED").count()
        assert not AdminAuditEvent.query.filter_by(target_type="payment", target_id=payment_id).count()
        assert not LedgerTransaction.query.filter_by(payment_id=payment_id).count()


def test_cutover_and_replay(migrated_postgres):
    owner, runtime, identities, submitted, historic = migrated_postgres
    _, provider, admin = identities
    assert approve(runtime, admin, historic).status_code == 409
    assert approve(runtime, admin, submitted, revision=0).status_code == 409
    result = approve(runtime, admin, submitted)
    assert result.status_code == 200
    assert not result.json.get("already_approved")
    assert approve(runtime, admin, submitted).json["already_approved"] is True
    assert journal_details(owner, submitted) == (True, admin, [
        ("payment_clearing", None, 12347), ("platform_commission", None, -2469), ("provider_pending", provider, -9878),
    ])
    with owner.app_context():
        assert not LedgerTransaction.query.filter_by(payment_id=historic).count()


@pytest.mark.parametrize(("amount", "expected"), [
    ("0.01", [1, -1]), ("0.02", [2, -2]), ("0.03", [3, -1, -2]),
])
def test_tiny_payments_use_exact_nonzero_lines(migrated_postgres, amount, expected):
    owner, runtime, identities, _, _ = migrated_postgres
    payment = seed_payment(owner, identities, amount=amount)
    assert approve(runtime, identities[2], payment).status_code == 200
    assert [line[2] for line in journal_details(owner, payment)[2]] == expected


@pytest.mark.parametrize("stage", [
    "INSERT INTO ledger_accounts", "INSERT INTO payment_events", "INSERT INTO admin_audit_events",
    "INSERT INTO ledger_transactions", "INSERT INTO ledger_lines", "SELECT public.seal_ledger_transaction",
    "commit",
])
def test_all_approval_stages_roll_back_together(migrated_postgres, stage):
    owner, runtime, _, _, _ = migrated_postgres
    identities = seed_identity(owner)
    payment = seed_payment(owner, identities)

    def statement_failure(_conn, _cursor, statement, _parameters, _context, _executemany):
        if statement.startswith(stage):
            raise SQLAlchemyError("fixture write failure")

    def commit_failure(_conn):
        raise SQLAlchemyError("fixture pre-commit failure")

    hook, callback = ("commit", commit_failure) if stage == "commit" else ("before_cursor_execute", statement_failure)
    with runtime.app_context():
        engine = db.engine
    event.listen(engine, hook, callback)
    try:
        assert approve(runtime, identities[2], payment).status_code == 503
    finally:
        event.remove(engine, hook, callback)
    assert_unapproved(owner, payment)
    with owner.app_context():
        assert not LedgerAccount.query.filter_by(provider_id=identities[1]).count()


def test_runtime_direct_verification_requires_allocation(migrated_postgres):
    owner, runtime, identities, _, _ = migrated_postgres
    payment = seed_payment(owner, identities)
    with runtime.app_context():
        db.session.execute(text(
            "UPDATE payments SET status='VERIFIED', reviewed_by=:actor, reviewed_at=CURRENT_TIMESTAMP WHERE id=:id"
        ), {"id": payment, "actor": identities[2]})
        with pytest.raises(IntegrityError, match="requires its sealed allocation"):
            db.session.commit()
        db.session.rollback()
    assert_unapproved(owner, payment)
    with owner.app_context():
        duplicate = Payment(
            appointment_id=db.session.get(Payment, payment).appointment_id,
            student_id=identities[0], amount=Decimal("1"), reference=uuid4().hex, status="VERIFIED",
        )
        db.session.add(duplicate)
        with pytest.raises(IntegrityError, match="must transition from submitted"):
            db.session.flush()
        db.session.rollback()


def test_concurrent_approvals_and_account_creation(migrated_postgres):
    owner, runtime, _, _, _ = migrated_postgres
    identities = seed_identity(owner)
    first, second = (seed_payment(owner, identities) for _ in range(2))
    barrier = Barrier(3, timeout=15)

    def worker(payment):
        barrier.wait()
        result = approve(runtime, identities[2], payment)
        return result.status_code, result.json.get("already_approved", False)

    with ThreadPoolExecutor(max_workers=3) as workers:
        outcomes = list(workers.map(worker, (first, second, first)))
    assert sorted(outcomes) == [(200, False), (200, False), (200, True)]
    with owner.app_context():
        assert LedgerAccount.query.filter_by(provider_id=identities[1], kind="provider_pending").count() == 1
        assert LedgerTransaction.query.filter(LedgerTransaction.payment_id.in_((first, second))).count() == 2


def test_concurrent_payouts_cannot_overdraw_one_booking(migrated_postgres):
    owner, runtime, identities, _, _ = migrated_postgres
    admin = identities[2]
    payment_id = seed_payment(owner, identities)
    assert approve(runtime, admin, payment_id).status_code == 200
    with owner.app_context():
        db.session.get(Payment, payment_id).appointment.status = "completed"
        db.session.commit()
    with runtime.app_context():
        role = db.session.execute(text("""
            SELECT current_user, rolsuper, rolbypassrls,
                   pg_has_role(current_user, 'learn2play_financial_runtime', 'member')
            FROM pg_roles WHERE rolname = current_user
        """)).one()
        assert tuple(role) == ("phase2_flask", False, False, True)

    start = Barrier(2, timeout=10)
    first, second = [
        {"request_id": str(uuid4()), "amount": "6000", "reference": uuid4().hex,
         "destination": "Wallet ending 1234", "paid_at": "2025-01-01T10:00:00+08:00"}
        for _ in range(2)
    ]

    def payout(fields, barrier=None):
        client = runtime.test_client()
        with client.session_transaction() as session:
            session["_user_id"] = str(admin)
            session["_fresh"] = True
        if barrier:
            barrier.wait()
        return client.post(f"/admin/payments/{payment_id}/finance/payout_recorded", data=fields)

    with ThreadPoolExecutor(max_workers=2) as pool:
        racing = [pool.submit(payout, fields, start) for fields in (first, second)]
        results = [future.result(timeout=30) for future in racing]
    assert sorted(response.status_code for response in results) == [303, 409]
    assert "exceeds the payable earnings" in next(r for r in results if r.status_code == 409).get_data(as_text=True)
    winner = (first, second)[next(i for i, response in enumerate(results) if response.status_code == 303)]
    assert payout(winner).status_code == 303
    assert payout({**winner, "amount": "1"}).status_code == 409
    with runtime.app_context():
        payment = db.session.get(Payment, payment_id)
        history = events(payment_id)
        assert len(history) == 1 and history[0].after["reference"] == winner["reference"]
        original = allocation(payment, payment.appointment)
        payout_entry = LedgerTransaction.query.filter_by(payment_id=payment_id, kind="settlement").one()
        assert payout_entry.sealed and payout_entry.original_transaction_id == original.id
        assert payout_entry.admin_audit_id == history[0].id
        assert sorted(line.centavos for line in LedgerLine.query.filter_by(transaction_id=payout_entry.id)) == [-6000, 6000]
        totals = balances(original, payment.appointment, history)
        assert (totals["payable"], totals["paid"]) == (3878, 6000)


def test_authorization_switch_and_resubmitted_proof(migrated_postgres, monkeypatch):
    owner, runtime, identities, _, _ = migrated_postgres
    student, provider, admin = identities
    payment = seed_payment(owner, identities)
    assert approve(runtime, provider, payment).status_code == 403
    with monkeypatch.context() as settings:
        settings.setitem(runtime.config, "PAYMENT_LEDGER_APPROVAL_ENABLED", False)
        assert approve(runtime, admin, payment).status_code == 503
    assert_unapproved(owner, payment)
    with owner.app_context():
        booking = db.session.get(Payment, payment).appointment_id
    assert approve(runtime, admin, payment, action="reject").status_code == 200
    client = runtime.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = str(student)
        session["_fresh"] = True
    with patch("Backend.finance.payments.receipts_bucket", return_value=MagicMock()):
        response = client.post(f"/api/payments/bookings/{booking}/submit", data={
            "method": "GCash", "transaction_reference": uuid4().hex,
            "receipt": (BytesIO(PNG), "current.png"),
        })
    assert response.status_code == 200
    assert approve(runtime, admin, payment, revision=1).status_code == 409
    assert approve(runtime, admin, payment, revision=2).status_code == 200


@pytest.mark.parametrize(("amount", "currency"), [("0", "PHP"), ("10", "USD")])
def test_invalid_persisted_amount_or_currency(migrated_postgres, amount, currency):
    owner, runtime, identities, _, _ = migrated_postgres
    payment = seed_payment(owner, identities, amount=amount, currency=currency)
    assert approve(runtime, identities[2], payment).status_code == 409
    assert_unapproved(owner, payment)


def test_uncertain_commit_returns_existing_decision_on_retry(migrated_postgres):
    owner, runtime, identities, _, _ = migrated_postgres
    payment = seed_payment(owner, identities)
    commit = db.session.commit

    def committed_without_acknowledgement():
        commit()
        raise SQLAlchemyError("fixture lost acknowledgement after commit")

    with patch("Backend.finance.payments.db.session.commit", side_effect=committed_without_acknowledgement):
        assert approve(runtime, identities[2], payment).status_code == 503
    assert approve(runtime, identities[2], payment).json["already_approved"] is True
    with owner.app_context():
        assert PaymentEvent.query.filter_by(payment_id=payment, event_type="VERIFIED").count() == 1
        assert AdminAuditEvent.query.filter_by(target_type="payment", target_id=payment).count() == 1
        assert LedgerTransaction.query.filter_by(payment_id=payment).count() == 1


@pytest.mark.parametrize("corruption", ["amount", "account", "provider", "event", "audit"])
def test_database_rejects_wrong_allocation_shape_or_provenance(migrated_postgres, corruption):
    owner, runtime, identities, _, historic = migrated_postgres
    payment_id = seed_payment(owner, identities)
    with owner.app_context():
        wrong_event = PaymentEvent.query.filter_by(payment_id=historic, event_type="VERIFIED").one().id

    def incorrect_post(payment, appointment, verification, terms):
        commission, provider = terms
        provider_account = _allocation_account(
            "provider_available" if corruption == "account" else "provider_pending", "PHP",
            identities[0] if corruption == "provider" else appointment.provider_id,
        )
        lines = [
            (_allocation_account("payment_clearing", "PHP", None), commission + provider),
            (_allocation_account("platform_commission", "PHP", None), -commission),
            (provider_account, -provider),
        ]
        if corruption == "amount":
            lines[1] = (lines[1][0], -commission - 1)
            lines[2] = (lines[2][0], -provider + 1)
        return post_transaction(
            kind="allocation", currency="PHP", reason="Fixture boundary check",
            actor_id=payment.reviewed_by, payment_id=payment.id, appointment_id=appointment.id,
            provider_id=appointment.provider_id,
            payment_event_id=wrong_event if corruption == "event" else verification.id, lines=lines,
        )

    from Backend.admin.admin_audit import record_admin_event

    def wrong_target(**fields):
        return record_admin_event(**(fields | {"target_id": historic}))

    target, replacement = ("record_admin_event", wrong_target) if corruption == "audit" else (
        "post_initial_allocation", incorrect_post,
    )
    with patch(f"Backend.finance.payments.{target}", side_effect=replacement):
        assert approve(runtime, identities[2], payment_id).status_code == 503
    assert_unapproved(owner, payment_id)


def test_duplicate_transfer_claim_still_blocks_approval(migrated_postgres):
    owner, runtime, identities, _, _ = migrated_postgres
    reference = uuid4().hex
    first, second = (seed_payment(owner, identities, reference=reference) for _ in range(2))
    assert approve(runtime, identities[2], first).status_code == 409
    assert approve(runtime, identities[2], second).status_code == 409
    assert_unapproved(owner, first)
    assert_unapproved(owner, second)
