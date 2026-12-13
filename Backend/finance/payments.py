"""Manual payment workflow. Storage credentials never leave the backend."""
import logging
import os
import re
import secrets
import uuid
import warnings
import tempfile
from io import BytesIO
from pathlib import Path
from decimal import Decimal

from flask import Blueprint, current_app, request, render_template, jsonify, redirect, send_file, session, url_for
from flask_login import current_user, login_required
from supabase import create_client
from PIL import Image, UnidentifiedImageError

from sqlalchemy import case, func, or_
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from Backend.finance import provider_finance as finance
from Backend.admin.admin_audit import AuditAction, AuditReason, AuditTarget, record_admin_event
from Backend.finance.financial_ledger import approval_complete, approval_ready, initial_allocation_terms, post_initial_allocation
from Backend.finance.reconciliation import TRANSITIONS, STATES, ReconciliationError, decide
from Backend.extensions import db
from Backend.database.models import AdminAuditEvent, Appointment, LedgerTransaction, Payment, PaymentEvent, utcnow
from Backend.routes.routes import admin_required, error, format_dt_pht

payments = Blueprint("payments", __name__)
MAX_RECEIPT_BYTES = 5 * 1024 * 1024
METHODS = ("GCash", "Maya", "Bank transfer")
ACTIVE = ("pending", "accepted", "scheduled")
PAYMENT_SUBMISSION_STATUSES = ("accepted", "scheduled")
PAYMENT_SUBMITTABLE_STATES = ("PENDING", "REJECTED")


MAX_RECEIPT_DIMENSION = 8192
MAX_RECEIPT_PIXELS = 16_000_000
QR_BUCKET_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")
QR_OBJECT_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*\.(?:jpe?g|png)", re.IGNORECASE)
_STAGING_INSTRUCTION_MARKERS = (
    "do not send money",
    "staging only",
    "test only",
    "do not pay",
)


def is_staging_payment_instructions(config=None):
    """Detect whether non-production/staging payment safety messaging is active.

    Does not infer staging solely from PAYMENT_DEMO; checks explicit staging
    environment flags and staging/no-money safety warnings in PAYMENT_INSTRUCTIONS.
    """
    cfg = current_app.config if config is None else config
    app_env = str(cfg.get("APP_ENV") or "").strip().lower()
    if app_env == "staging":
        return True
    if str(os.environ.get("PAYMENT_STAGING", "")).strip().lower() == "true":
        return True
    instructions = str(cfg.get("PAYMENT_INSTRUCTIONS") or "").strip().lower()
    return any(marker in instructions for marker in _STAGING_INSTRUCTION_MARKERS)

PAYMENT_DIAGNOSTIC_CATEGORIES = frozenset(
    {
        "demo_mode_enabled",
        "missing_qr_configuration",
        "invalid_qr_filename",
        "missing_qr_object",
        "invalid_bucket_configuration",
        "public_bucket_rejected",
        "storage_auth_failure",
        "storage_connectivity_failure",
        "invalid_image",
        "receipt_upload_failure",
        "database_persistence_failure",
        "payment_ledger_prerequisite_failure",
    }
)


class PaymentStoragePrivacyError(RuntimeError):
    """Raised when a configured payment storage bucket is not confirmed private."""


def log_payment_diagnostic(
    logger,
    *,
    category,
    outcome="failed",
    exc=None,
    correlation_id=None,
    level=logging.WARNING,
):
    """Emit a sanitized structured diagnostic log entry for payment operations.

    Never logs secrets, service role keys, raw provider error bodies, filenames,
    or user PII.
    """
    safe_category = category if category in PAYMENT_DIAGNOSTIC_CATEGORIES else "receipt_upload_failure"
    safe_outcome = outcome if outcome in ("ok", "warning", "failed", "blocked") else "failed"
    exc_name = type(exc).__name__ if exc is not None else "None"
    corr = correlation_id or secrets.token_hex(6)
    logger.log(
        level,
        "payment_diagnostic category=%s outcome=%s exception=%s correlation_id=%s",
        safe_category,
        safe_outcome,
        exc_name,
        corr,
    )
    return corr


def _exception_http_status(exc):
    for attr in ("status_code", "status", "code"):
        val = getattr(exc, attr, None)
        if isinstance(val, int) and not isinstance(val, bool):
            return val
        if isinstance(val, str) and val.isdigit():
            return int(val)
    return None


def _classify_storage_exception(exc, *, default_category="storage_connectivity_failure"):
    if isinstance(exc, PaymentStoragePrivacyError):
        return "public_bucket_rejected"
    if isinstance(exc, FileNotFoundError):
        return "missing_qr_object" if default_category == "missing_qr_object" else default_category
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return "storage_connectivity_failure"
    status = _exception_http_status(exc)
    if status in (401, 403):
        return "storage_auth_failure"
    if status == 404:
        return "missing_qr_object" if default_category == "missing_qr_object" else "invalid_bucket_configuration"
    if status is not None and status >= 500:
        return "storage_connectivity_failure"
    exc_name = type(exc).__name__.lower()
    if "timeout" in exc_name or "connect" in exc_name or "network" in exc_name:
        return "storage_connectivity_failure"
    if "auth" in exc_name or "permission" in exc_name or "unauthorized" in exc_name:
        return "storage_auth_failure"
    if isinstance(exc, OSError):
        return "storage_connectivity_failure"
    if not os.environ.get("SUPABASE_URL", "").strip() or not os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "").strip():
        return "storage_auth_failure"
    return default_category


def valid_image(content, png):
    """Check container integrity and fully decode a bounded, static PNG/JPEG.

    Pillow's truncated-image recovery remains disabled (its default). Restricting
    plugins avoids invoking unrelated image decoders on untrusted receipt bytes.
    """
    expected = "PNG" if png else "JPEG"
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(content), formats=[expected]) as image:
                width, height = image.size
                if (not 0 < width <= MAX_RECEIPT_DIMENSION
                        or not 0 < height <= MAX_RECEIPT_DIMENSION
                        or width * height > MAX_RECEIPT_PIXELS
                        or getattr(image, "n_frames", 1) != 1):
                    return False
                image.verify()
            # verify() checks structure, not pixel decompression. Reopen and load
            # the entire image so invalid IDAT/JPEG scan data cannot pass.
            with Image.open(BytesIO(content), formats=[expected]) as image:
                image.load()
        return True
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError,
            Image.DecompressionBombError, Image.DecompressionBombWarning):
        return False


def new_payment(appointment):
    return Payment(appointment_id=appointment.id, student_id=appointment.student_id,
                   amount=Decimal(appointment.price).quantize(Decimal("0.01")),
                   reference="L2P-" + uuid.uuid4().hex.upper())


def receipts_bucket():
    if current_app.config.get("PAYMENT_RECEIPTS_LOCAL_ENABLED"):
        if not current_app.config.get("PAYMENT_RECEIPTS_LOCAL_ALLOWED"):
            raise RuntimeError("Local receipt storage is not allowed in this environment.")
        return LocalPrivateReceiptStorage(current_app.config.get("PAYMENT_RECEIPTS_LOCAL_DIR", ""))
    return private_payment_bucket(current_app.config["PAYMENT_RECEIPTS_BUCKET"])


class LocalPrivateReceiptStorage:
    """Explicitly opt-in, private receipt storage confined to the temp tree."""

    def __init__(self, directory):
        if not directory:
            raise RuntimeError("Local receipt storage directory is not configured.")
        configured_root = Path(directory)
        if configured_root.is_symlink():
            raise RuntimeError("Local receipt storage directory is invalid.")
        self.root = configured_root.resolve()
        temp_root = Path(tempfile.gettempdir()).resolve()
        try:
            self.root.relative_to(temp_root)
        except ValueError as exc:
            raise RuntimeError("Local receipt storage must be inside the temporary directory.") from exc
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, key):
        if not isinstance(key, str) or not key or "\\" in key or key.startswith("/"):
            raise ValueError("Invalid local receipt key.")
        path = (self.root / key).resolve()
        try:
            path.relative_to(self.root)
        except ValueError as exc:
            raise ValueError("Invalid local receipt key.") from exc
        return path

    def upload(self, key, content, _options=None):
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        # Exclusive creation prevents overwrite if a generated key collides.
        with path.open("xb") as receipt:
            receipt.write(content)

    def download(self, key):
        path = self._path(key)
        if not path.is_file():
            raise FileNotFoundError
        return path.read_bytes()

    def remove(self, keys):
        for key in keys:
            path = self._path(key)
            if path.exists():
                path.unlink()


def private_payment_bucket(name):
    # Fail closed if an operator accidentally configures a public bucket.
    client = create_client(
        os.environ.get("SUPABASE_URL", "").strip(),
        os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "").strip(),
    )
    metadata = client.storage.get_bucket(name)
    public = metadata.get("public") if isinstance(metadata, dict) else getattr(metadata, "public", None)
    if public is not False:
        raise PaymentStoragePrivacyError("Payment storage must be private")
    return client.storage.from_(name)


def diagnose_qr_asset(config=None):
    """Validate payment QR configuration and return (bucket, key, diagnostic_category)."""
    cfg = current_app.config if config is None else config
    if cfg.get("PAYMENT_DEMO", True):
        return None, None, "demo_mode_enabled"
    raw_bucket = cfg.get("PAYMENT_QR_BUCKET")
    raw_key = cfg.get("PAYMENT_QR_OBJECT")
    bucket = raw_bucket.strip() if isinstance(raw_bucket, str) else ""
    key = raw_key.strip() if isinstance(raw_key, str) else ""
    if not bucket or not key:
        return None, None, "missing_qr_configuration"
    receipts_name = (cfg.get("PAYMENT_RECEIPTS_BUCKET") or "").strip()
    if not QR_BUCKET_RE.fullmatch(bucket) or bucket.casefold() == receipts_name.casefold():
        return None, None, "invalid_bucket_configuration"
    if not QR_OBJECT_RE.fullmatch(key):
        return None, None, "invalid_qr_filename"
    return bucket, key, None


def private_qr_asset():
    bucket, key, _reason = diagnose_qr_asset(current_app.config)
    if bucket is None or key is None:
        return None
    return bucket, key


def can_submit_payment(payment, appointment):
    return (payment.status in PAYMENT_SUBMITTABLE_STATES
            and appointment.status in PAYMENT_SUBMISSION_STATUSES)


def discard(path):
    try:
        receipts_bucket().remove([path])
    except Exception:
        current_app.logger.warning("Payment receipt cleanup failed; reconciliation required.")


def owned_payment(booking_id, lock=False):
    query = Payment.query.filter_by(appointment_id=booking_id, student_id=current_user.id)
    if lock:
        query = query.with_for_update()
    return query.first()


def transfer_claims(payment, blocking_only=False):
    """Compare using the same database expressions as the unique index.

    Submissions never reserve a transfer. Pending/rejected rows do not block approval;
    their current reference still appears in admin warnings for investigation.
    """
    if not payment.method or not payment.transaction_reference:
        return []
    query = Payment.query.filter(
        Payment.id != payment.id,
        func.lower(func.trim(Payment.method)) == func.lower(func.trim(payment.method)),
        func.lower(func.trim(Payment.transaction_reference)) == func.lower(func.trim(payment.transaction_reference)),
    )
    if blocking_only:
        query = query.filter(Payment.status.in_(("SUBMITTED", "VERIFIED")))
    return query.order_by(Payment.id).all()


def verified_transfer_conflict(exc):
    """Identify only our unique index violation, without exposing driver errors."""
    diagnostic = getattr(exc.orig, "diag", None)
    return (getattr(diagnostic, "constraint_name", None) == "uq_payments_verified_transfer"
            or "uq_payments_verified_transfer" in str(exc.orig))


def record_event(payment, event_type, previous_status, actor_id, **audit_fields):
    event = PaymentEvent(
        payment_id=payment.id, appointment_id=payment.appointment_id,
        student_id=payment.student_id, actor_id=actor_id,
        reviewer_id=payment.reviewed_by, event_type=event_type,
        previous_status=previous_status, new_status=payment.status,
        revision=payment.submission_revision, receipt_path=payment.receipt_path,
        method=payment.method, transaction_reference=payment.transaction_reference,
        rejection_reason=payment.rejection_reason, submitted_at=payment.submitted_at,
        reviewed_at=payment.reviewed_at, created_at=utcnow(), **audit_fields,
    )
    db.session.add(event)
    return event


def preserve_legacy_snapshot(payment, actor_id):
    # No guessed past events: record only the facts still present, observed now.
    if payment.submission_revision == 0 and (
            payment.receipt_path or payment.submitted_at or payment.reviewed_at
            or payment.status != "PENDING"):
        if not PaymentEvent.query.filter_by(payment_id=payment.id, event_type="LEGACY_SNAPSHOT").first():
            record_event(payment, "LEGACY_SNAPSHOT", payment.status, actor_id)
            # Flush before changing the projection; snapshot values are scalars.
            db.session.flush()


def event_details(event):
    result = dict(id=event.id, event_type=event.event_type, revision=event.revision,
                  previous_status=event.previous_status, new_status=event.new_status,
                  created_at=event.created_at.isoformat(),
                  submitted_at=event.submitted_at.isoformat() if event.submitted_at else None,
                  reviewed_at=event.reviewed_at.isoformat() if event.reviewed_at else None,
                  rejection_reason=event.rejection_reason,
                  receipt_url=url_for("payments.historical_receipt", payment_id=event.payment_id, event_id=event.id) if event.receipt_path else None)
    if event.reconciliation_state is not None:
        result.update(reconciliation_previous_state=event.reconciliation_previous_state,
                      reconciliation_state=event.reconciliation_state,
                      reconciliation_version=event.reconciliation_version,
                      reconciliation_explanation=event.reconciliation_explanation,
                      booking_status=event.booking_status,
                      booking_ended_at=event.booking_ended_at.isoformat() if event.booking_ended_at else None,
                      booking_ending_reason=event.booking_ending_reason)
    if current_user.is_admin:
        result.update(reviewer_id=event.reviewer_id,
                      reviewer=event.reviewer.display_name if event.reviewer else None,
                      actor_id=event.actor_id, actor_name=event.actor.display_name if event.actor else None,
                      decision_reason=event.decision_reason, confirmation_notes=event.confirmation_notes,
                      evidence_reference=event.evidence_reference, authority_name=event.authority_name,
                      authority_capacity=event.authority_capacity,
                      funds_received_confirmed=event.funds_received_confirmed,
                      independent_check_confirmed=event.independent_check_confirmed,
                      authorized_refund_confirmed=event.authorized_refund_confirmed,
                      account_holder_refund_confirmed=event.account_holder_refund_confirmed,
                      authorized_retention_confirmed=event.authorized_retention_confirmed,
                      method=event.method,
                      transaction_reference=event.transaction_reference)
    return result


def details(payment):
    result = dict(id=payment.id, booking_id=payment.appointment_id, reference=payment.reference,
                amount=format(payment.amount, ".2f"), currency=payment.appointment.currency,
                status=payment.status, method=payment.method,
                transaction_reference=payment.transaction_reference,
                submitted_at=payment.submitted_at.isoformat() if payment.submitted_at else None,
                reviewed_at=payment.reviewed_at.isoformat() if payment.reviewed_at else None,
                rejection_reason=payment.rejection_reason,
                submission_revision=payment.submission_revision,
                reconciliation_version=payment.reconciliation_version,
                booking_ended_at=payment.appointment.ended_at.isoformat() if payment.appointment.ended_at else None,
                booking_ending_reason=payment.appointment.ending_reason,
                **finance.public_reconciliation(payment))
    if current_user.is_admin:
        result["reviewed_by"] = payment.reviewer.display_name if payment.reviewer else None
    return result


@payments.after_request
def private_response(response):
    response.headers["Cache-Control"] = "no-store, private"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@payments.route("/payments")
@login_required
def history():
    rows = Payment.query.filter_by(student_id=current_user.id).order_by(Payment.created_at.desc()).all()
    return render_template("payments/history.html", rows=rows, format_dt=format_dt_pht)


@payments.route("/payments/bookings/<int:booking_id>")
@login_required
def student_payment(booking_id):
    payment = owned_payment(booking_id)
    if payment is None:
        return error("Payment not found.", 404)
    return render_template(
        "payments/detail.html",
        payment=payment,
        methods=METHODS,
        format_dt=format_dt_pht,
        can_submit=can_submit_payment(payment, payment.appointment),
        qr_configured=private_qr_asset() is not None,
        staging_payment_notice=is_staging_payment_instructions(current_app.config),
    )


@payments.get("/payments/bookings/<int:booking_id>/qr")
@login_required
def student_payment_qr(booking_id):
    payment = owned_payment(booking_id)
    if payment is None or not can_submit_payment(payment, payment.appointment):
        return error("Payment QR not found.", 404)
    bucket, key, reason = diagnose_qr_asset(current_app.config)
    if reason is not None:
        log_payment_diagnostic(
            current_app.logger,
            category=reason,
            outcome="blocked" if reason == "demo_mode_enabled" else "failed",
            level=logging.INFO if reason == "demo_mode_enabled" else logging.WARNING,
        )
        return error("Payment QR not found.", 404)
    # Release the database connection before accessing object storage.
    db.session.rollback()
    try:
        storage_bucket = private_payment_bucket(bucket)
    except Exception as exc:
        log_payment_diagnostic(
            current_app.logger,
            category=_classify_storage_exception(exc, default_category="invalid_bucket_configuration"),
            outcome="failed",
            exc=exc,
        )
        return error("Payment QR is temporarily unavailable.", 503)
    try:
        content = storage_bucket.download(key)
    except Exception as exc:
        log_payment_diagnostic(
            current_app.logger,
            category=_classify_storage_exception(exc, default_category="missing_qr_object"),
            outcome="failed",
            exc=exc,
        )
        return error("Payment QR is temporarily unavailable.", 503)
    is_png = key.lower().endswith(".png")
    if not isinstance(content, bytes) or len(content) > MAX_RECEIPT_BYTES or not valid_image(content, png=is_png):
        log_payment_diagnostic(
            current_app.logger,
            category="invalid_image",
            outcome="failed",
        )
        return error("Payment QR is temporarily unavailable.", 503)
    # The download ran outside the initial transaction. Read current eligibility.
    payment = owned_payment(booking_id)
    if payment is None or not can_submit_payment(payment, payment.appointment):
        return error("Payment QR not found.", 404)
    return send_file(BytesIO(content), mimetype="image/png" if is_png else "image/jpeg", conditional=False)


@payments.route("/api/payments/bookings/<int:booking_id>")
@login_required
def payment_info(booking_id):
    payment = owned_payment(booking_id)
    if not payment:
        return error("Payment not found.", 404)
    return jsonify(ok=True, payment=details(payment), history=[event_details(event) for event in payment.events])


@payments.route("/api/payments/bookings/<int:booking_id>/submit", methods=["POST"])
@login_required
def submit(booking_id):
    student_id = current_user.id
    payment = owned_payment(booking_id)
    if not payment:
        return error("Payment not found.", 404)
    appointment = Appointment.query.filter_by(id=booking_id).one()
    if appointment.status == "pending":
        return error("Wait for the provider to accept this booking before submitting payment.", 409)
    if not can_submit_payment(payment, appointment):
        return error("This payment cannot be submitted in its current state.", 409)
    transaction = request.form.get("transaction_reference", "").strip()
    method = request.form.get("method", "")
    if len(transaction) < 4 or len(transaction) > 120 or any(ord(c) < 32 for c in transaction):
        return error("Enter a transaction reference of 4–120 characters.")
    if method not in METHODS:
        return error("Choose a supported payment method.")
    upload = request.files.get("receipt")
    extension = Path(upload.filename or "").suffix.lower() if upload else ""
    if extension not in (".png", ".jpg", ".jpeg"):
        return error("Upload a PNG or JPEG receipt.")
    content = upload.read(MAX_RECEIPT_BYTES + 1)
    if len(content) > MAX_RECEIPT_BYTES:
        return error("Receipt must be no larger than 5 MB.", 413)
    png = extension == ".png"
    if upload.mimetype != ("image/png" if png else "image/jpeg") or not valid_image(content, png):
        log_payment_diagnostic(current_app.logger, category="invalid_image", outcome="failed", level=logging.INFO)
        return error("Receipt content does not match its image format.")
    path = f"{payment.student_id}/{payment.id}/{uuid.uuid4().hex}{extension}"
    snapshot = (payment.status, payment.receipt_path, payment.updated_at, payment.submission_revision)
    payment_id = payment.id
    # Do not keep a connection, transaction or row lock during network I/O.
    # Capture scalar values before rollback expires ORM objects.
    db.session.rollback()
    try:
        receipts_bucket().upload(path, content, {"content-type": "image/png" if png else "image/jpeg", "upsert": "false"})
    except Exception as exc:
        db.session.rollback()
        log_payment_diagnostic(
            current_app.logger,
            category=_classify_storage_exception(exc, default_category="receipt_upload_failure"),
            outcome="failed",
            exc=exc,
        )
        return error("Receipt storage is unavailable. Please retry.", 503)
    commit_started = False
    try:
        payment = Payment.query.filter_by(id=payment_id, appointment_id=booking_id,
                                          student_id=student_id).populate_existing().with_for_update().first()
        appointment = Appointment.query.filter_by(id=booking_id).populate_existing().with_for_update().first()
        if (payment is None or appointment is None or not can_submit_payment(payment, appointment)
                or (payment.status, payment.receipt_path, payment.updated_at, payment.submission_revision) != snapshot):
            db.session.rollback()
            discard(path)
            return error("This payment changed during upload. Reload before trying again.", 409)
        preserve_legacy_snapshot(payment, student_id)
        previous_status = payment.status
        payment.submission_revision += 1
        payment.receipt_path = path
        payment.transaction_reference = transaction
        payment.method = method
        payment.status = "SUBMITTED"
        payment.submitted_at = utcnow()
        payment.reviewed_by = None
        payment.reviewed_at = None
        payment.rejection_reason = None
        record_event(payment, "RESUBMITTED" if previous_status == "REJECTED" else "SUBMITTED", previous_status, student_id)
        db.session.flush()
        commit_started = True
        db.session.commit()
    except SQLAlchemyError as exc:
        db.session.rollback()
        log_payment_diagnostic(
            current_app.logger,
            category="database_persistence_failure",
            outcome="failed",
            exc=exc,
        )
        # A lost commit acknowledgement can leave both the payment and its
        # history pointing at this receipt. Keep it if the outcome is unknown.
        if commit_started:
            current_app.logger.warning("Receipt cleanup deferred for payment %s; commit outcome is uncertain.", payment_id)
            return error("Payment submission could not be confirmed. Reload to check its status before retrying.", 503)
        discard(path)
        return error("Payment could not be saved. Please retry.", 503)
    # Committed historical receipts are retained; only uncommitted uploads are discarded.
    return jsonify(ok=True, message="Submitted for manual review. Your payment is not yet verified.")


@payments.route("/payments/<int:payment_id>/receipt")
@login_required
def receipt(payment_id):
    payment = db.session.get(Payment, payment_id)
    if not payment or (not current_user.is_admin and payment.student_id != current_user.id) or not payment.receipt_path:
        return error("Receipt not found.", 404)
    path = payment.receipt_path
    db.session.rollback()
    try:
        content = receipts_bucket().download(path)
    except Exception as exc:
        log_payment_diagnostic(
            current_app.logger,
            category=_classify_storage_exception(exc, default_category="storage_connectivity_failure"),
            outcome="failed",
            exc=exc,
        )
        return error("Receipt is temporarily unavailable.", 503)
    return send_file(BytesIO(content), mimetype="image/png" if path.endswith(".png") else "image/jpeg",
                     download_name="receipt" + Path(path).suffix, as_attachment=True, max_age=0)


@payments.route("/api/admin/payments/<int:payment_id>/history")
@admin_required
def admin_history(payment_id):
    payment = db.session.get(Payment, payment_id)
    if payment is None:
        return error("Payment not found.", 404)
    return jsonify(ok=True, payment=details(payment), history=[event_details(event) for event in payment.events])


@payments.route("/payments/<int:payment_id>/events/<int:event_id>/receipt")
@login_required
def historical_receipt(payment_id, event_id):
    event = PaymentEvent.query.filter_by(id=event_id, payment_id=payment_id).first()
    if (event is None or not event.receipt_path
            or (not current_user.is_admin and (
                event.student_id != current_user.id or event.payment.student_id != current_user.id))):
        return error("Receipt not found.", 404)
    path = event.receipt_path
    db.session.rollback()
    try:
        content = receipts_bucket().download(path)
    except Exception as exc:
        log_payment_diagnostic(
            current_app.logger,
            category=_classify_storage_exception(exc, default_category="storage_connectivity_failure"),
            outcome="failed",
            exc=exc,
        )
        return error("Receipt is temporarily unavailable.", 503)
    return send_file(BytesIO(content), mimetype="image/png" if path.endswith(".png") else "image/jpeg",
                     download_name="receipt" + Path(path).suffix, as_attachment=True, max_age=0)


def _approval_ready_state():
    if not current_app.config.get("PAYMENT_LEDGER_APPROVAL_ENABLED"):
        return False
    try:
        return bool(approval_ready())
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.warning("Could not verify payment ledger approval readiness.")
        return False


@payments.route("/admin/payments")
@admin_required
def admin_payments():
    status = request.args.get("status", "SUBMITTED")
    if status not in ("PENDING", "SUBMITTED", "VERIFIED", "REJECTED", "ALL"):
        return error("Invalid payment status.")
    query = Payment.query
    selected_id = request.args.get("payment_id", type=int)
    if "payment_id" in request.args and selected_id is None:
        return error("Invalid payment identifier.")
    if selected_id is not None:
        query = query.filter_by(id=selected_id)
    if status != "ALL":
        query = query.filter_by(status=status)
    page = request.args.get("page", 1, type=int)
    pagination = query.order_by(Payment.updated_at.desc()).paginate(page=page, per_page=30, error_out=False)
    duplicate_claims = {payment.id: transfer_claims(payment) for payment in pagination.items}
    blocked_ids = {payment.id for payment in pagination.items
                   if any(claim.status in ("SUBMITTED", "VERIFIED") for claim in duplicate_claims[payment.id])}
    return render_template("payments/admin.html", rows=pagination.items, pagination=pagination,
                           status=status, format_dt=format_dt_pht,
                           duplicate_claims=duplicate_claims, blocked_ids=blocked_ids,
                           recon_transitions=TRANSITIONS, ledger_approval_ready=_approval_ready_state())


@payments.route("/api/admin/payments/<int:payment_id>/<action>", methods=["POST"])
@admin_required
def review(payment_id, action):
    if action not in ("approve", "reject"):
        return error("Unsupported payment action.")
    payment = Payment.query.filter_by(id=payment_id).populate_existing().with_for_update().first()
    if not payment:
        return error("Payment not found.", 404)
    appointment = Appointment.query.filter_by(id=payment.appointment_id).populate_existing().with_for_update().one()
    if (payment.status != "SUBMITTED" or appointment.status not in ACTIVE) and not (
        action == "approve" and payment.status == "VERIFIED"
    ):
        return error("Only submitted payments for active bookings can be reviewed.", 409)
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return error("Provide a valid review object.")
    if action == "approve" and data.get("confirmed") is not True:
        return error("Confirm independent verification of the receiving account.")
    reason = data.get("reason", "")
    if not isinstance(reason, str):
        return error("Enter a rejection reason.")
    reason = reason.strip()
    if action == "reject" and not 5 <= len(reason) <= 500:
        return error("Enter a meaningful rejection reason of 5–500 characters.")
    revision = data.get("expected_revision")
    if type(revision) is not int or not 0 <= revision <= 2**31 - 1:
        return error("Provide the receipt revision you reviewed.")
    if revision != payment.submission_revision:
        return error("The receipt revision changed. Reload and review the current proof.", 409)
    try:
        if action == "approve" and not approval_ready():
            log_payment_diagnostic(
                current_app.logger,
                category="payment_ledger_prerequisite_failure",
                outcome="blocked",
            )
            return error("Financial payment approvals are currently unavailable.", 503)
        if payment.status == "VERIFIED":
            if approval_complete(payment_id, revision):
                return jsonify(ok=True, already_approved=True, payment=details(payment))
            return error("This payment was already verified and requires review before any financial change.", 409)
        if action == "approve" and PaymentEvent.query.filter_by(
            payment_id=payment_id, new_status="VERIFIED",
        ).first() is not None:
            return error("Earlier verification history requires manual review.", 409)
        if action == "approve":
            if payment.method not in METHODS or not payment.transaction_reference or not payment.transaction_reference.strip():
                return error("Valid payment method and transaction reference are required before verification.", 409)
            if transfer_claims(payment, blocking_only=True):
                return error("Conflicting transfer claim: another submitted or verified payment uses this method and transaction reference. Review all matching claims and reject any incorrect claim before approving. An already verified transfer cannot be allocated again.", 409)
            terms = initial_allocation_terms(payment, appointment)
        preserve_legacy_snapshot(payment, current_user.id)
        previous_status = payment.status
        payment.status = "VERIFIED" if action == "approve" else "REJECTED"
        payment.reviewed_by = current_user.id
        payment.reviewed_at = utcnow()
        payment.rejection_reason = reason if action == "reject" else None
        verification = record_event(payment, payment.status, previous_status, current_user.id)
        if action == "approve":
            db.session.flush()
            record_admin_event(
                actor=current_user, action=AuditAction.PAYMENT_APPROVED, target_type=AuditTarget.PAYMENT,
                target_id=payment_id, reason=AuditReason.RECEIVING_ACCOUNT_CHECKED,
                before={"payment_status": previous_status},
                after={"payment_status": "VERIFIED", "currency": appointment.currency,
                       "amount_centavos": sum(terms)},
                verification_event_id=verification.id,
            )
            db.session.flush()
            post_initial_allocation(payment, appointment, verification, terms)
        db.session.commit()
    except ValueError:
        db.session.rollback()
        return error("Payment evidence or financial details require manual review.", 409)
    except IntegrityError as exc:
        db.session.rollback()
        if action == "approve" and verified_transfer_conflict(exc):
            return error("This transfer was already verified for another payment. Refresh the queue and reconcile the conflicting claims.", 409)
        constraint = getattr(getattr(exc.orig, "diag", None), "constraint_name", None)
        if action == "approve" and constraint in {
            "uq_ledger_initial_allocation", "uq_ledger_payment_event_kind", "uq_admin_audit_verification_event",
        }:
            try:
                if approval_complete(payment_id, revision):
                    saved = db.session.get(Payment, payment_id)
                    return jsonify(ok=True, already_approved=True, payment=details(saved))
            except SQLAlchemyError:
                db.session.rollback()
                return error("Review could not be saved. Please retry.", 503)
            return error("Existing financial records require manual review.", 409)
        return error("Review could not be saved. Please retry.", 503)
    except SQLAlchemyError as exc:
        db.session.rollback()
        log_payment_diagnostic(
            current_app.logger,
            category="database_persistence_failure",
            outcome="failed",
            exc=exc,
        )
        return error("Review could not be saved. Please retry.", 503)
    message = (
        "Payment verified and initial ledger allocation recorded."
        if action == "approve"
        else "Payment rejected. The student can view the reason and submit updated proof."
    )
    return jsonify(ok=True, message=message, payment=details(payment))


@payments.route("/admin/payments/reconciliation")
@admin_required
def reconciliation_queue():
    state = request.args.get("state", "NEEDS_REVIEW")
    states = (*STATES, "PARTIALLY_REFUNDED", "REFUND_REVIEW")
    if state not in (*states, "ALL"):
        return error("Choose a valid reconciliation state.")
    query = Payment.query.join(Appointment).filter(Appointment.status.in_(("cancelled", "rejected")))
    if state != "ALL":
        grouped = {}
        rows = (finance.financial_events().add_entity(Payment).join(Payment, Payment.id == AdminAuditEvent.target_id)
                .join(Appointment, Appointment.id == Payment.appointment_id)
                .filter(Payment.status == "VERIFIED", Appointment.status.in_(("cancelled", "rejected")),
                        AdminAuditEvent.action.in_(finance.REFUND_HISTORY_ACTIONS))
                .order_by(AdminAuditEvent.id))
        for event, payment in rows:
            grouped.setdefault(payment, []).append(event)
        overrides = {payment.id: finance.refund_status(payment, finance.refund_cases(history))
                     for payment, history in grouped.items()}
        overrides = {payment_id: status for payment_id, status in overrides.items() if status}
        effective = case(overrides, value=Payment.id, else_=Payment.reconciliation_state) if overrides else Payment.reconciliation_state
        query = query.filter(effective.in_(("NEEDS_REVIEW", "REFUND_REVIEW")) if state == "NEEDS_REVIEW"
                             else effective == state)
    pagination = query.order_by(Payment.updated_at.desc()).paginate(page=request.args.get("page", 1, type=int), per_page=30, error_out=False)
    duplicate_claims = {payment.id: transfer_claims(payment) for payment in pagination.items}
    blocked_ids = {payment.id for payment in pagination.items if any(claim.status in ("SUBMITTED", "VERIFIED") for claim in duplicate_claims[payment.id])}
    return render_template("payments/admin.html", rows=pagination.items, pagination=pagination,
                           status="ALL", format_dt=format_dt_pht, duplicate_claims=duplicate_claims,
                           blocked_ids=blocked_ids, recon_transitions=TRANSITIONS,
                           reconciliation_mode=True, recon_state=state, recon_states=states,
                           ledger_approval_ready=_approval_ready_state())


def legacy_reconciliation_options(payment, allocated, history):
    options = TRANSITIONS.get(payment.reconciliation_state, ())
    if not allocated:
        return options
    if history:
        return ()
    return tuple(state for state in options if state not in ("REFUND_PENDING", "REFUNDED"))


@payments.context_processor
def reconciliation_template_context():
    def reconciliation_view(payment):
        history = finance.events(payment.id) if payment.status == "VERIFIED" else []
        status = finance.refund_status(payment, finance.refund_cases(history))
        allocated = current_user.is_admin and finance.allocation(payment, payment.appointment) is not None
        return status, legacy_reconciliation_options(payment, allocated, history), allocated
    return {"reconciliation_view": reconciliation_view}


@payments.route("/api/admin/payments/<int:payment_id>/reconcile", methods=["POST"])
@admin_required
def reconcile(payment_id):
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return error("Provide a valid reconciliation object.")
    try:
        payment = Payment.query.filter_by(id=payment_id).populate_existing().with_for_update().first()
        if payment is None:
            return error("Payment not found.", 404)
        appointment = Appointment.query.filter_by(id=payment.appointment_id).populate_existing().with_for_update().one()
        allocated = finance.allocation(payment, appointment)
        history = finance.events(payment.id) if allocated else []
        state = data.get("state")
        if allocated and (history or state in ("REFUND_PENDING", "REFUNDED")):
            raise ReconciliationError("Use the financial records page for refunds on allocated payments.")
        decide(payment, appointment, current_user.id, data)
        db.session.commit()
    except ReconciliationError as exc:
        db.session.rollback()
        return error(exc.message, exc.status)
    except SQLAlchemyError:
        db.session.rollback()
        return error("Reconciliation could not be saved. Please retry.", 503)
    return jsonify(ok=True, payment=details(payment), message="External confirmation recorded. The application did not process a refund or move money.")


def verified_finances(provider_id=None, *, participant_id=None):
    query = (Payment.query.join(Appointment).filter(Payment.status == "VERIFIED")
             .order_by(Payment.id.desc()))
    if provider_id is not None:
        query = query.filter(Appointment.provider_id == provider_id)
    if participant_id is not None:
        query = query.filter(or_(Appointment.provider_id == participant_id, Appointment.student_id == participant_id))
    for payment in query:
        appointment = payment.appointment
        journal = finance.allocation(payment, appointment)
        history = finance.events(payment.id)
        yield payment, journal, history


@payments.get("/provider/earnings")
@login_required
def provider_earnings():
    totals = dict(earned=0, pending=0, payable=0, paid=0)
    payouts = []
    for payment, journal, history in verified_finances(current_user.id):
        if journal is None:
            continue
        balances = finance.balances(journal, payment.appointment, history)
        for key in totals:
            totals[key] += balances[key]
        payouts.extend(event for event in history if event.action == "payout_recorded")
    payouts.sort(key=lambda event: event.id, reverse=True)
    return render_template("payments/earnings.html", totals=totals, payouts=payouts, money=format_centavos)


def format_centavos(amount):
    major, minor = divmod(amount, 100)
    return f"PHP {major:,}.{minor:02d}"


def payout_recovery_context(payment_id, request_id, actor_id):
    pending = session.get("payout_recovery")
    if (pending and pending["payment_id"] == payment_id
            and pending["actor_id"] == actor_id and pending["request_id"] == request_id):
        return pending
    return None


def payout_recovery_page(pending, *, fresh=False):
    status = "uncertain"
    balance = entry = None
    if fresh:
        try:
            payment = db.session.get(Payment, pending["payment_id"], populate_existing=True)
            if payment is not None and payment.status == "VERIFIED":
                journal = finance.allocation(payment, payment.appointment)
                if journal is not None:
                    request_id = uuid.UUID(pending["request_id"])
                    matches = finance.financial_events().filter_by(correlation_id=request_id).all()
                    if not matches:
                        finance.assert_unique_reference("payout_recorded", pending["reference"])
                        status = "not_found"
                    elif len(matches) == 1:
                        candidate = matches[0]
                        if (candidate.target_type == "payment_finance"
                                and candidate.target_id == payment.id
                                and candidate.actor_id == pending["actor_id"]
                                and candidate.action == "payout_recorded"
                                and (candidate.after or {}).get("request_fingerprint") == pending["fingerprint"]
                                and candidate.after.get("reference") == pending["reference"]
                                and LedgerTransaction.query.filter_by(
                                    payment_id=payment.id, admin_audit_id=candidate.id,
                                    kind="settlement", sealed=True,
                                    original_transaction_id=journal.id,
                                ).count() == 1):
                            entry = candidate
                            status = "recorded"
                    if status != "uncertain":
                        balance = finance.balances(journal, payment.appointment, finance.events(payment.id))["payable"]
        except (SQLAlchemyError, ReconciliationError):
            db.session.rollback()
            status = "uncertain"
    return render_template("payments/finance.html", recovery=pending, recovery_status=status,
                           recovered_payout=entry, recovery_balance=balance, money=format_centavos), (
                               503 if status == "uncertain" else 200
                           )


@payments.get("/admin/payments/finance")
@admin_required
def financial_records():
    if "recover" in request.args:
        pending = payout_recovery_context(request.args.get("payment_id", type=int),
                                          request.args["recover"], current_user.id)
        if pending is None:
            return error("Payout recovery not found.", 404)
        return payout_recovery_page(pending, fresh=True)
    try:
        operations_ready = finance.approval_ready() is True
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.warning("Could not check financial ledger readiness.")
        operations_ready = False
    selected_id = request.args.get("payment_id", type=int)
    selected = None
    rows = []
    manual = []
    for payment, journal, history in verified_finances():
        cases = finance.refund_cases(history)
        balances = finance.balances(journal, payment.appointment, history) if journal else None
        legacy = journal is None or payment.reconciliation_state in ("REFUND_PENDING", "REFUNDED")
        pending = any(finance.needs_follow_up(case) for case in cases.values())
        row = dict(payment=payment, balances=balances, cases=cases, legacy=legacy,
                   refund_status=finance.refund_status(payment, cases),
                   can_approve=all("confirmed" in case for case in cases.values()),
                   payouts=[event for event in history if event.action == "payout_recorded"],
                   manual_notes=[event for event in history if event.action == "legacy_reviewed"])
        if legacy or pending:
            manual.append(row)
        rows.append(row)
        if payment.id == selected_id:
            selected = row
    return render_template("payments/finance.html", rows=rows, manual=manual, selected=selected,
                           money=format_centavos, new_request_id=uuid.uuid4,
                           operations_ready=operations_ready, open_discrepancy=finance.open_discrepancy)


@payments.post("/admin/payments/<int:payment_id>/finance/<action>")
@admin_required
def update_financial_record(payment_id, action):
    if action not in ("payout_recorded", "legacy_reviewed", *finance.REFUND_HISTORY_ACTIONS):
        return error("Unknown financial action.", 404)
    data = request.form
    recovery = None
    try:
        request_id = finance.financial_request(data)
        if action == "payout_recorded":
            actor_id = current_user.id
            if "recover" in request.args:
                pending = payout_recovery_context(payment_id, request.args["recover"], actor_id)
                if pending is None:
                    return error("Payout recovery not found.", 404)
                if (str(request_id.id) != pending["request_id"]
                        or request_id.fingerprint != pending["fingerprint"]):
                    raise ReconciliationError("Retry with the original payout details and request ID.")
            recovery = dict(payment_id=payment_id, actor_id=actor_id, request_id=str(request_id.id),
                            fingerprint=request_id.fingerprint, reference=finance.reference(data))
        elif "recover" in request.args:
            return error("Payout recovery not found.", 404)
        finance.write_ready()
        payment = Payment.query.filter_by(id=payment_id).populate_existing().with_for_update().first()
        if payment is None or payment.status != "VERIFIED":
            raise ReconciliationError("Verified payment not found.", 404)
        appointment = Appointment.query.filter_by(id=payment.appointment_id).populate_existing().with_for_update().one()
        history = finance.events(payment.id)
        if finance.is_recorded_request(request_id, payment, current_user.id, action):
            db.session.rollback()
            return redirect(url_for("payments.financial_records", payment_id=payment_id), code=303)
        journal = finance.allocation(payment, appointment)
        manual_only = journal is None or payment.reconciliation_state in ("REFUND_PENDING", "REFUNDED")
        if manual_only:
            if action != "legacy_reviewed":
                raise ReconciliationError("This payment requires manual reconciliation.")
            notes = finance.text_field(data.get("reason"), "manual reconciliation notes")
            finance.audit(payment, current_user.id, action, request_id, {"reason": notes})
        elif action == "legacy_reviewed":
            raise ReconciliationError("This payment has an allocation and uses the normal financial workflow.")
        elif action == "payout_recorded":
            finance.record_payout(payment, appointment, journal, history, current_user.id, request_id, data)
        else:
            finance.change_refund(payment, appointment, journal, history, current_user.id, request_id, action, data)
        db.session.commit()
    except ReconciliationError as exc:
        db.session.rollback()
        return error(exc.message, exc.status)
    except SQLAlchemyError:
        db.session.rollback()
        if recovery is not None:
            session["payout_recovery"] = recovery
            return payout_recovery_page(recovery)
        return error("Financial record could not be confirmed. Reload before retrying.", 503)
    return redirect(url_for("payments.financial_records", payment_id=payment_id), code=303)
