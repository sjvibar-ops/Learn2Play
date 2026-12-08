"""Per-payment settlement and refund records backed by the sealed journal."""
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
from json import dumps
from uuid import UUID

from sqlalchemy import text

if __package__:
    from .extensions import db
    from .financial_ledger import _allocation_account, allocate_payment, approval_ready, post_transaction
    from .models import AdminAuditEvent, LedgerAccount, LedgerLine, LedgerTransaction, PaymentEvent
    from .reconciliation import ReconciliationError, text_field
else:
    from extensions import db
    from financial_ledger import _allocation_account, allocate_payment, approval_ready, post_transaction
    from models import AdminAuditEvent, LedgerAccount, LedgerLine, LedgerTransaction, PaymentEvent
    from reconciliation import ReconciliationError, text_field


REFUND_ACTIONS = ("refund_approved", "refund_recorded", "refund_confirmed")
REFUND_HISTORY_ACTIONS = (*REFUND_ACTIONS, "refund_resolved", "refund_approval_corrected",
                          "refund_reference_corrected", "refund_discrepancy", "refund_discrepancy_resolved")
REFUND_PUBLIC_MESSAGES = {
    "REFUND_PENDING": "Your refund is awaiting external recording or confirmation.",
    "REFUND_REVIEW": "Your refund requires manual financial review.",
    "PARTIALLY_REFUNDED": "A partial external refund was confirmed.",
    "REFUNDED": "The full external refund was confirmed.",
}


@dataclass(frozen=True)
class FinancialRequest:
    id: UUID
    fingerprint: str


def financial_request(form):
    try:
        request_id = UUID(form.get("request_id"))
    except (TypeError, ValueError, AttributeError):
        raise ReconciliationError("A valid request ID is required.", 400) from None
    # The endpoint reads the first value for each field. Exclude transport
    # fields so renewing a CSRF token does not change the financial request.
    payload = {key: form.get(key) for key in form if key not in ("request_id", "csrf_token")}
    fingerprint = sha256(dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
    return FinancialRequest(request_id, fingerprint)


def is_recorded_request(request, payment, actor_id, action):
    recorded = financial_events().filter_by(correlation_id=request.id).all()
    if not recorded:
        return False
    if len(recorded) == 1:
        entry = recorded[0]
        if (entry.target_id == payment.id and entry.actor_id == actor_id and entry.action == action
                and (entry.after or {}).get("request_fingerprint") == request.fingerprint):
            return True
    raise ReconciliationError("This request ID is already recorded and does not match this submission. Review financial history before retrying.")


def allocation(payment, appointment):
    if payment.status != "VERIFIED" or appointment.currency != "PHP":
        return None
    journal = LedgerTransaction.query.filter_by(
        kind="allocation", sealed=True, payment_id=payment.id,
        appointment_id=appointment.id, provider_id=appointment.provider_id, currency="PHP",
    ).one_or_none()
    if journal is None:
        return None
    verification = db.session.get(PaymentEvent, journal.payment_event_id)
    if (verification is None or verification.event_type != "VERIFIED"
            or verification.payment_id != payment.id or verification.appointment_id != appointment.id
            or verification.revision != payment.submission_revision
            or verification.actor_id != payment.reviewed_by or journal.actor_id != payment.reviewed_by):
        return None
    try:
        commission, provider = allocate_payment(payment.amount, "PHP")
    except ValueError:
        return None
    expected = {"payment_clearing": commission + provider, "provider_pending": -provider}
    if commission:
        expected["platform_commission"] = -commission
    rows = (db.session.query(LedgerAccount.kind, LedgerAccount.provider_id, LedgerLine.centavos)
            .join(LedgerLine, LedgerLine.account_id == LedgerAccount.id)
            .filter(LedgerLine.transaction_id == journal.id).all())
    actual = {kind: amount for kind, owner, amount in rows
              if owner == (appointment.provider_id if kind == "provider_pending" else None)}
    return journal if len(rows) == len(expected) and actual == expected else None


def financial_events():
    return AdminAuditEvent.query.filter((AdminAuditEvent.target_type == "payment_finance") |
           ((AdminAuditEvent.target_type == "payment") & AdminAuditEvent.action.in_(REFUND_HISTORY_ACTIONS)))


def events(payment_id):
    return financial_events().filter_by(target_id=payment_id).order_by(AdminAuditEvent.id).all()


def refund_cases(history):
    cases = {}
    for event in history:
        if event.action == "refund_approved":
            cases[event.id] = {"approved": event, "terms": event, "corrections": []}
        elif event.action in REFUND_HISTORY_ACTIONS:
            case_id = event.related_event_id or event.after.get("legacy_refund_case_id")
            if case_id not in cases:
                continue
            case = cases[case_id]
            stage = event.action.removeprefix("refund_")
            if stage in ("approval_corrected", "reference_corrected"):
                case["corrections"].append(event)
                stage = "terms" if stage == "approval_corrected" else "recorded"
            if stage == "discrepancy":
                case.pop("discrepancy_resolved", None)
            case[stage] = event
    return cases


def open_discrepancy(case):
    return "discrepancy" in case and "discrepancy_resolved" not in case


def needs_follow_up(case):
    return ("confirmed" not in case or open_discrepancy(case)
            or (case["confirmed"].after["manual_centavos"] and "resolved" not in case))


def refund_status(payment, cases):
    if not cases:
        return None
    if any(open_discrepancy(case) or ("confirmed" in case and needs_follow_up(case))
           for case in cases.values()):
        return "REFUND_REVIEW"
    if any(needs_follow_up(case) for case in cases.values()):
        return "REFUND_PENDING"
    refunded = sum(case["confirmed"].after["amount"] for case in cases.values())
    return "REFUNDED" if refunded == int(payment.amount * 100) else "PARTIALLY_REFUNDED"


def public_reconciliation(payment, *, cases=None):
    status = None
    if payment is not None and payment.status == "VERIFIED":
        if cases is None:
            cases = refund_cases(events(payment.id))
        status = refund_status(payment, cases)
    return {
        "reconciliation_state": status or (payment.reconciliation_state if payment else None),
        "reconciliation_explanation": (REFUND_PUBLIC_MESSAGES[status] if status else
                                       payment.reconciliation_explanation if payment else None),
    }


def balances(journal, appointment, history):
    amounts = Counter()
    related = (db.session.query(LedgerAccount.kind, LedgerLine.centavos)
               .select_from(LedgerTransaction)
               .join(LedgerLine, LedgerLine.transaction_id == LedgerTransaction.id)
               .join(LedgerAccount, LedgerAccount.id == LedgerLine.account_id)
               .filter(LedgerTransaction.sealed.is_(True), LedgerTransaction.payment_id == journal.payment_id))
    for kind, amount in related:
        amounts[kind] += amount
    unpaid = -amounts["provider_pending"] - amounts["provider_available"]
    paid = -amounts["provider_settlement"]
    held = any(needs_follow_up(case) for case in refund_cases(history).values())
    payable = (appointment.status == "completed" and not held
               and appointment.payment.reconciliation_state in ("NOT_REQUIRED", "RETAINED"))
    return {"pending": unpaid if not payable else 0, "payable": unpaid if payable else 0,
            "paid": paid, "earned": unpaid + paid, "available_account": -amounts["provider_available"]}


def integer(value, label):
    if isinstance(value, str) and len(value) <= 19 and value.isascii() and value.isdecimal():
        value = int(value)
    if type(value) is not int or not 0 <= value <= 2**63 - 1:
        raise ReconciliationError(f"Enter {label} in whole centavos.", 400)
    return value


def reference(data):
    value = text_field(data.get("reference"), "an external transaction reference", maximum=120, minimum=1)
    if any(ord(character) < 32 for character in value):
        raise ReconciliationError("Enter the external transaction reference on one line.", 400)
    return value


def write_ready():
    if not approval_ready():
        raise ReconciliationError("Ledger recording is unavailable.", 503)
    # Serialize reference checks across bookings. Payment and appointment locks
    # still coordinate with the existing review and booking-end paths.
    db.session.execute(text("SELECT pg_advisory_xact_lock(673941028)"))


def audit(payment, actor_id, action, request_id, payload, related=None, *, target_type="payment_finance"):
    entry = AdminAuditEvent(actor_id=actor_id, action=action, target_type=target_type,
                            target_id=payment.id, correlation_id=request_id.id,
                            after={**payload, "request_fingerprint": request_id.fingerprint},
                            related_event_id=related)
    db.session.add(entry)
    db.session.flush()
    return entry


def assert_unique_reference(action, value):
    # JSON is the existing immutable source of the external record.
    actions = ("refund_recorded", "refund_reference_corrected") if action.startswith("refund_") else (action,)
    match = AdminAuditEvent.query.filter(
        AdminAuditEvent.action.in_(actions),
        db.func.lower(AdminAuditEvent.after["reference"].as_string()) == value.lower(),
    ).first()
    if match:
        raise ReconciliationError("This external transaction reference has already been recorded.")


def post(journal, entry, kind, lines):
    provider_kinds = {"provider_pending", "provider_available", "provider_settlement"}
    accounts = [(_allocation_account(account, "PHP", journal.provider_id if account in provider_kinds else None), amount)
                for account, amount in lines if amount]
    if accounts:
        post_transaction(kind=kind, currency="PHP", lines=accounts, reason=entry.action,
                         actor_id=entry.actor_id, admin_audit_id=entry.id, payment_id=journal.payment_id,
                         appointment_id=journal.appointment_id, provider_id=journal.provider_id,
                         original_transaction_id=journal.id)


def record_payout(payment, appointment, journal, history, actor_id, request_id, data):
    amount = integer(data.get("amount"), "a payout amount")
    totals = balances(journal, appointment, history)
    if not 0 < amount <= totals["payable"]:
        raise ReconciliationError("The payout exceeds the payable earnings for this booking.")
    external = reference(data)
    assert_unique_reference("payout_recorded", external)
    destination = text_field(data.get("destination"), "a masked destination or destination reference",
                             maximum=100, minimum=1)
    try:
        paid_at = datetime.fromisoformat(data.get("paid_at", ""))
        if paid_at.utcoffset() is None or paid_at > datetime.now(timezone.utc):
            raise ValueError
    except (TypeError, ValueError, OverflowError):
        raise ReconciliationError("Enter an external payout date and time with a timezone.", 400) from None
    entry = audit(payment, actor_id, "payout_recorded", request_id, {
        "provider_id": appointment.provider_id, "amount": amount, "currency": "PHP",
        "reference": external, "destination": destination, "paid_at": paid_at.isoformat(),
        "status": "recorded", "allocation_id": journal.id,
    })
    available = min(amount, totals["available_account"])
    post(journal, entry, "settlement", [("provider_pending", amount - available),
                                        ("provider_available", available), ("provider_settlement", -amount)])
    return entry


def refund_terms(payment, journal, cases, data):
    amount = integer(data.get("amount"), "a refund amount")
    if not amount or any("confirmed" not in case for case in cases.values()):
        raise ReconciliationError("Enter a positive refund and finish any existing refund first.")
    commission, provider = allocate_payment(payment.amount, "PHP")
    previous_commission = sum(case["terms"].after["platform"] for case in cases.values())
    previous_provider = sum(case["terms"].after["provider"] for case in cases.values())
    remaining_commission, remaining_provider = commission - previous_commission, provider - previous_provider
    if amount > remaining_commission + remaining_provider:
        raise ReconciliationError("The refund exceeds the remaining verified allocation.")
    reason = text_field(data.get("reason"), "the refund decision reason")
    override = data.get("platform")
    if override not in (None, ""):
        platform = integer(override, "the approved platform portion")
    else:
        # Round the cumulative default refunds so splitting a refund into
        # small amounts does not change the aggregate split.
        previous_default = sum(case["terms"].after["amount"] for case in cases.values()
                               if not case["terms"].after["override"])
        default_platform = (previous_default + amount + 2) // 5 - (previous_default + 2) // 5
        platform = min(remaining_commission, max(0, amount - remaining_provider,
                       default_platform))
    if platform > min(amount, remaining_commission) or amount - platform > remaining_provider:
        raise ReconciliationError("The approved split exceeds the refundable allocation.")
    return {
        "amount": amount, "platform": platform, "provider": amount - platform,
        "reason": reason, "override": override not in (None, ""), "allocation_id": journal.id,
    }


def change_refund(payment, appointment, journal, history, actor_id, request_id, action, data):
    cases = refund_cases(history)
    if action == "refund_approved":
        if appointment.status not in ("cancelled", "rejected", "completed"):
            raise ReconciliationError("Close the booking through the booking or attendance workflow before approving a refund.")
        return audit(payment, actor_id, action, request_id, refund_terms(payment, journal, cases, data),
                     target_type="payment")
    case_id = integer(data.get("case_id"), "a refund case ID")
    case = cases.get(case_id)
    if not case:
        raise ReconciliationError("Refund case not found.", 404)
    approval = case["approved"]
    terms = case["terms"]
    stage = action.removeprefix("refund_")
    if stage in ("approval_corrected", "reference_corrected"):
        if "confirmed" in case:
            raise ReconciliationError("A confirmed refund requires manual review.")
        if stage == "approval_corrected":
            if "recorded" in case:
                raise ReconciliationError("An amount discrepancy after external recording requires manual review.")
            payload = refund_terms(payment, journal, {key: row for key, row in cases.items() if key != case_id}, data)
            payload["previous_event_id"] = terms.id
            payload["previous_amount"] = terms.after["amount"]
        else:
            if "recorded" not in case:
                raise ReconciliationError("Record the external refund before correcting its reference.")
            external = reference(data)
            assert_unique_reference(action, external)
            recorded = case["recorded"]
            payload = {"reference": external, "amount": recorded.after["amount"],
                       "previous_event_id": recorded.id, "previous_reference": recorded.after["reference"],
                       "reason": text_field(data.get("reason"), "the correction reason")}
        return audit(payment, actor_id, action, request_id, payload, case_id, target_type=approval.target_type)
    if stage in ("discrepancy", "discrepancy_resolved"):
        if "recorded" not in case or (stage == "discrepancy") == open_discrepancy(case):
            raise ReconciliationError("This manual review action is unavailable.")
        return audit(payment, actor_id, action, request_id,
                     {"reason": text_field(data.get("reason"), "manual review notes")},
                     case_id, target_type=approval.target_type)
    if stage in case:
        raise ReconciliationError("This refund step was already recorded.")
    if stage == "recorded":
        external = reference(data)
        amount = integer(data.get("amount"), "the externally refunded amount")
        if amount != terms.after["amount"]:
            raise ReconciliationError("The amount sent must match the approved refund.")
        assert_unique_reference(action, external)
        return audit(payment, actor_id, action, request_id, {"reference": external, "amount": amount},
                     case_id, target_type=approval.target_type)
    if stage == "resolved":
        if "confirmed" not in case or not case["confirmed"].after["manual_centavos"]:
            raise ReconciliationError("This refund has no confirmed amount awaiting manual resolution.")
        notes = text_field(data.get("reason"), "manual resolution notes")
        return audit(payment, actor_id, action, request_id, {"reason": notes},
                     case_id, target_type=approval.target_type)
    if "recorded" not in case:
        raise ReconciliationError("Record the external reference before confirming that the refund was sent.")
    if open_discrepancy(case):
        raise ReconciliationError("Resolve the refund discrepancy before confirming.")
    recorded = case["recorded"]
    expected = data.get("expected_record_id")
    if (expected is not None or recorded.action == "refund_reference_corrected") and (
        integer(expected, "the current external record ID") != recorded.id
    ):
        raise ReconciliationError("The external reference changed. Reload before confirming.")
    if data.get("account_holder_confirmed") != "yes":
        raise ReconciliationError("Confirm that the authorized account holder verified the refund was sent.", 400)
    notes = text_field(data.get("reason"), "account-holder confirmation")
    totals = balances(journal, appointment, history)
    decision = terms.after
    unpaid = min(decision["provider"], totals["pending"] + totals["payable"])
    available = min(unpaid, totals["available_account"])
    manual = decision["provider"] - unpaid
    confirmation = {
        "reason": notes, "amount": decision["amount"], "reference": case["recorded"].after["reference"],
        "manual_centavos": manual, "provider_reversed": unpaid, "platform_reversed": decision["platform"],
    }
    related_id = approval.id
    if approval.target_type != "payment":
        # Historical approvals are immutable. The database only allows direct
        # audit links between events with identical targets.
        confirmation["legacy_refund_case_id"] = approval.id
        related_id = None
    entry = audit(payment, actor_id, action, request_id, confirmation, related_id, target_type="payment")
    post(journal, entry, "refund", [("platform_commission", decision["platform"]),
                                    ("provider_pending", unpaid - available), ("provider_available", available),
                                    ("payment_clearing", -decision["platform"] - unpaid)])
    return entry
