import hmac
import hashlib
import re
import secrets
from datetime import datetime, date
from flask import Blueprint, render_template, request, redirect, url_for, flash, session, jsonify, current_app
from sqlalchemy import func
from models import db, Payment, Customer, Order, User, SystemSetting
from routes.auth import login_required, role_required, cashier_required, get_current_user, get_role_home_url

payments_bp = Blueprint('payments', __name__)

ALLOWED_RECORD_PAYMENT_METHODS = ['Cash at Counter', 'Cash on Delivery', 'GCash', 'Check']


def generate_payment_number():
    year = datetime.now().year
    seq = Payment.query.count() + 1
    while Payment.query.filter_by(payment_number=f"PAY-{year}-{seq:04d}").first():
        seq += 1
    return f"PAY-{year}-{seq:04d}"


def _generate_gcash_reference():
    return f"GC{datetime.utcnow().strftime('%y%m%d')}{secrets.randbelow(9000000) + 1000000}"


def _get_gcash_gateway_mode():
    mode = (current_app.config.get('GCASH_GATEWAY_MODE') or '').strip().lower()
    if mode in ('sandbox', 'merchant_qr', 'live'):
        return mode
    return 'merchant_qr' if current_app.config.get('IS_PRODUCTION') else 'sandbox'


def _compute_gcash_signature(gateway_txn_id, payment_id, order_id, amount):
    secret = (current_app.config.get('SECRET_KEY') or 'water-refilling-station-local-secret-key-2026').encode('utf-8')
    payload = f"{gateway_txn_id}:{payment_id}:{order_id}:{float(amount):.2f}".encode('utf-8')
    return hmac.new(secret, payload, hashlib.sha256).hexdigest()


def _can_access_payment(user, payment):
    if not user or not payment:
        return False
    if user.role in ['admin', 'cashier']:
        return True
    if user.role == 'customer':
        return user.customer_id is not None and payment.customer_id == user.customer_id
    return False


def _normalize_ph_mobile(raw_mobile):
    digits = re.sub(r'\D', '', raw_mobile or '')
    if digits.startswith('639') and len(digits) == 12:
        digits = '0' + digits[2:]
    if re.match(r'^09\d{9}$', digits):
        return digits
    return None


def _finalize_gcash_paid(payment, order, reference_no, mobile_digits=None, verified_by_user_id=None, source_note='Verified'):
    now_utc = datetime.utcnow()
    payment.payment_status = 'Paid'
    if mobile_digits:
        payment.gcash_mobile_number = mobile_digits
    payment.reference_no = reference_no
    payment.verified_at = now_utc
    payment.payment_date = now_utc
    if verified_by_user_id:
        payment.received_by = verified_by_user_id
    masked = f"{mobile_digits[:4]}***{mobile_digits[-3:]}" if mobile_digits and len(mobile_digits) >= 7 else 'GCash'
    payment.notes = f"GCash {source_note} ({masked}) | Ref #{reference_no}"

    order.amount_paid = round(order.amount_paid + payment.amount, 2)
    if order.amount_paid >= order.total_amount:
        order.payment_status = 'Paid'
    else:
        order.payment_status = 'Partial'


def create_gcash_payment_session(order, customer_id, gcash_mobile=None):
    """Create a server-signed Pending GCash payment session for an order."""
    amount_due = round(max(0.0, order.total_amount - order.amount_paid), 2)
    gateway_txn_id = f"GCASH-{secrets.token_hex(6).upper()}"
    now_utc = datetime.utcnow()

    payment = Payment(
        payment_number=generate_payment_number(),
        customer_id=customer_id,
        order_id=order.id,
        amount=amount_due,
        payment_method='GCash',
        payment_status='Pending',
        gateway_transaction_id=gateway_txn_id,
        gcash_mobile_number=gcash_mobile,
        payment_date=now_utc,
        reference_no=None,
        notes=f"Online GCash checkout initiated for Order #{order.order_number}",
        received_by=None
    )
    db.session.add(payment)
    db.session.flush()

    payment.verification_token = _compute_gcash_signature(
        gateway_txn_id, payment.id, order.id, payment.amount
    )
    order.payment_status = 'Pending'
    db.session.commit()
    return payment


@payments_bp.route('/')
@role_required('admin', 'cashier', 'customer')
def index():
    user = get_current_user()
    search = request.args.get('search', '').strip()
    date_filter = request.args.get('date', '').strip()
    payment_method = request.args.get('method', '').strip()
    status_filter = request.args.get('status', '').strip()

    query = Payment.query

    if user.role == 'customer':
        if not user.customer_id:
            return render_template(
                'payments/index.html',
                payments=[],
                total_collected=0.0,
                search=search,
                selected_date=date_filter,
                selected_method=payment_method,
                selected_status=status_filter,
                customers=[]
            )
        query = query.filter(Payment.customer_id == user.customer_id)

    if search:
        search_filter = f"%{search}%"
        query = query.join(Customer).filter(
            (Payment.payment_number.ilike(search_filter)) |
            (Customer.name.ilike(search_filter)) |
            (Payment.reference_no.ilike(search_filter)) |
            (Payment.gateway_transaction_id.ilike(search_filter))
        )

    if date_filter:
        try:
            filter_date = datetime.strptime(date_filter, '%Y-%m-%d').date()
            start_date = datetime.combine(filter_date, datetime.min.time())
            end_date = datetime.combine(filter_date, datetime.max.time())
            query = query.filter(Payment.payment_date >= start_date, Payment.payment_date <= end_date)
        except ValueError:
            pass

    if payment_method:
        query = query.filter(Payment.payment_method == payment_method)

    if status_filter:
        query = query.filter(Payment.payment_status == status_filter)

    payments = query.order_by(Payment.payment_date.desc()).all()

    # Only count confirmed Paid transactions in total collected
    total_collected = sum(p.amount for p in payments if p.payment_status == 'Paid')

    customers = []
    if user.role in ['admin', 'cashier']:
        customers = Customer.query.filter_by(is_active=True).order_by(Customer.name.asc()).all()

    return render_template(
        'payments/index.html',
        payments=payments,
        total_collected=total_collected,
        search=search,
        selected_date=date_filter,
        selected_method=payment_method,
        selected_status=status_filter,
        customers=customers
    )


@payments_bp.route('/receivables')
@role_required('admin', 'cashier')
def receivables():
    customers_with_balance = Customer.query.filter(Customer.outstanding_balance > 0).order_by(Customer.outstanding_balance.desc()).all()
    total_uncollected = sum(c.outstanding_balance for c in customers_with_balance)

    unpaid_orders = Order.query.filter(
        Order.payment_status.in_(['Unpaid', 'Partial', 'Failed']),
        Order.delivery_status == 'Delivered'
    ).order_by(Order.created_at.desc()).all()

    return render_template(
        'payments/receivables.html',
        customers=customers_with_balance,
        total_uncollected=total_uncollected,
        unpaid_orders=unpaid_orders
    )


@payments_bp.route('/record', methods=['POST'])
@role_required('admin', 'cashier')
def record():
    customer_id = request.form.get('customer_id', type=int)
    order_id = request.form.get('order_id', type=int) or None
    amount = float(request.form.get('amount', 0.0) or 0.0)
    payment_method = request.form.get('payment_method', 'Cash at Counter').strip()
    reference_no = request.form.get('reference_no', '').strip()
    notes = request.form.get('notes', '').strip()

    if payment_method not in ALLOWED_RECORD_PAYMENT_METHODS:
        flash(f"Unsupported payment method '{payment_method}'. Only Cash, GCash, or Check are allowed.", 'danger')
        return redirect(request.referrer or url_for('payments.index'))

    if not customer_id or amount <= 0:
        flash('Please select a valid customer and payment amount greater than zero.', 'danger')
        return redirect(request.referrer or url_for('payments.index'))

    if payment_method == 'GCash' and not reference_no:
        flash('Please enter the GCash Reference Number for GCash payments.', 'warning')
        return redirect(request.referrer or url_for('payments.index'))

    customer = Customer.query.get_or_404(customer_id)
    now_utc = datetime.utcnow()

    pay = Payment(
        payment_number=generate_payment_number(),
        customer_id=customer.id,
        order_id=order_id,
        amount=amount,
        payment_method=payment_method,
        payment_status='Paid',
        gateway_transaction_id=f"GCASH-COL-{secrets.token_hex(4).upper()}" if payment_method == 'GCash' else None,
        verified_at=now_utc,
        payment_date=now_utc,
        reference_no=reference_no,
        notes=notes or f'Balance payment collection for {customer.name}',
        received_by=session.get('user_id')
    )
    db.session.add(pay)

    customer.outstanding_balance = max(0.0, customer.outstanding_balance - amount)

    if order_id:
        order = db.session.get(Order, order_id)
        if order:
            order.amount_paid += amount
            if order.amount_paid >= order.total_amount:
                order.payment_status = 'Paid'
            else:
                order.payment_status = 'Partial'

    db.session.commit()
    flash(f'Payment of ₱{amount:,.2f} recorded successfully for {customer.name}! Receipt #{pay.payment_number}.', 'success')
    return redirect(request.referrer or url_for('payments.index'))


@payments_bp.route('/<int:id>/receipt')
@role_required('admin', 'cashier', 'customer')
def receipt(id):
    user = get_current_user()
    payment = Payment.query.get_or_404(id)
    if not _can_access_payment(user, payment):
        flash('Access restricted: You can only view receipts for your own payments.', 'danger')
        return redirect(get_role_home_url(user.role))
    return render_template('payments/receipt.html', payment=payment)


@payments_bp.route('/gcash/initiate/<int:order_id>', methods=['POST'])
@role_required('customer', 'admin', 'cashier')
def gcash_initiate(order_id):
    """Initiate or resume a GCash-only online payment session for an unpaid/failed/pending order."""
    user = get_current_user()
    order = Order.query.get_or_404(order_id)

    if user.role == 'customer' and (not user.customer_id or order.customer_id != user.customer_id):
        flash('Access restricted: You can only pay for your own orders.', 'danger')
        return redirect(get_role_home_url(user.role))

    if order.delivery_status == 'Cancelled':
        flash('Cannot initiate payment for a cancelled order.', 'warning')
        return redirect(url_for('orders.view', id=order.id))

    if order.payment_status == 'Paid' or order.balance_due <= 0:
        flash(f'Order #{order.order_number} is already paid.', 'info')
        return redirect(url_for('orders.view', id=order.id))

    existing_pending = Payment.query.filter_by(
        order_id=order.id,
        payment_method='GCash',
        payment_status='Pending'
    ).order_by(Payment.id.desc()).first()

    if existing_pending and abs(existing_pending.amount - order.balance_due) < 0.01:
        payment = existing_pending
    else:
        payment = create_gcash_payment_session(order, order.customer_id)

    return redirect(url_for('payments.gcash_checkout', gateway_txn_id=payment.gateway_transaction_id))


@payments_bp.route('/gcash/checkout/<gateway_txn_id>', methods=['GET'])
@role_required('customer', 'admin', 'cashier')
def gcash_checkout(gateway_txn_id):
    """Render the exclusive GCash payment gateway checkout & verification page."""
    user = get_current_user()
    payment = Payment.query.filter_by(gateway_transaction_id=gateway_txn_id).first_or_404()

    if not _can_access_payment(user, payment):
        flash('Access restricted: You do not have permission to access this GCash checkout session.', 'danger')
        return redirect(get_role_home_url(user.role))

    order = payment.order
    gateway_mode = _get_gcash_gateway_mode()
    gcash_merchant_name = SystemSetting.get_setting('gcash_merchant_name', current_app.config.get('GCASH_MERCHANT_NAME', 'Water Refilling System'))
    gcash_account_number = SystemSetting.get_setting('gcash_account_number', current_app.config.get('GCASH_MERCHANT_NUMBER', '0917-555-9283'))

    # Only generate/expose simulated sandbox OTP when explicitly in sandbox mode
    demo_otp = None
    if gateway_mode == 'sandbox' and payment.payment_status == 'Pending':
        otp_session_key = f'gcash_otp_{gateway_txn_id}'
        demo_otp = session.get(otp_session_key)
        if not demo_otp:
            demo_otp = f"{secrets.randbelow(900000) + 100000}"
            session[otp_session_key] = demo_otp

    signature = payment.verification_token or _compute_gcash_signature(
        payment.gateway_transaction_id, payment.id, order.id, payment.amount
    )

    prefill_mobile = payment.gcash_mobile_number or (order.contact_number if order else '')

    return render_template(
        'payments/gcash_checkout.html',
        payment=payment,
        order=order,
        gateway_mode=gateway_mode,
        gcash_merchant_name=gcash_merchant_name,
        gcash_account_number=gcash_account_number,
        signature=signature,
        demo_otp=demo_otp,
        prefill_mobile=prefill_mobile
    )


@payments_bp.route('/gcash/verify/<gateway_txn_id>', methods=['POST'])
@role_required('customer', 'admin', 'cashier')
def gcash_verify(gateway_txn_id):
    """
    GCash verification handler supporting:
      - sandbox mode: local test/demo OTP verification
      - merchant_qr / live mode: customer can submit reference no. (stays Pending) or mark Pending/Failed,
        but CANNOT self-confirm Paid without Admin/Cashier verification or signed PSP webhook.
    """
    user = get_current_user()
    payment = Payment.query.filter_by(gateway_transaction_id=gateway_txn_id).first_or_404()

    if not _can_access_payment(user, payment):
        flash('Access restricted: Unauthorized GCash verification attempt.', 'danger')
        return redirect(get_role_home_url(user.role))

    order = payment.order
    if not order:
        flash('Associated order record not found.', 'danger')
        return redirect(get_role_home_url(user.role))

    if payment.payment_status != 'Pending':
        flash(f'Transaction {gateway_txn_id} is already finalized with status: {payment.payment_status}.', 'info')
        return redirect(url_for('payments.gcash_checkout', gateway_txn_id=gateway_txn_id))

    submitted_sig = request.form.get('signature', '').strip()
    expected_sig = _compute_gcash_signature(
        payment.gateway_transaction_id, payment.id, order.id, payment.amount
    )
    if not submitted_sig or not payment.verification_token or not (
        hmac.compare_digest(submitted_sig, payment.verification_token)
        and hmac.compare_digest(submitted_sig, expected_sig)
    ):
        flash('Security verification failed: Invalid transaction signature. Status unchanged.', 'danger')
        return redirect(url_for('payments.gcash_checkout', gateway_txn_id=gateway_txn_id)), 403

    gateway_mode = _get_gcash_gateway_mode()
    action = request.form.get('action', 'confirm').strip()
    otp_session_key = f'gcash_otp_{gateway_txn_id}'
    now_utc = datetime.utcnow()

    if action == 'pending':
        flash(f'GCash payment {gateway_txn_id} remains Pending. Complete payment anytime from your order details.', 'warning')
        return redirect(url_for('orders.view', id=order.id))

    if action == 'fail':
        fail_reason = request.form.get('fail_reason', 'Payment declined or cancelled at GCash gateway.').strip()
        payment.payment_status = 'Failed'
        payment.verified_at = now_utc
        payment.notes = f"GCash Failed: {fail_reason}"
        if order.amount_paid <= 0:
            order.payment_status = 'Failed'
        session.pop(otp_session_key, None)
        db.session.commit()
        flash('GCash payment failed or was cancelled. You can retry payment via GCash.', 'danger')
        return redirect(url_for('payments.gcash_checkout', gateway_txn_id=gateway_txn_id))

    if action == 'submit_reference':
        # Production Merchant QR mode: record submitted reference while keeping Pending until verified
        digits = _normalize_ph_mobile(request.form.get('gcash_mobile', ''))
        submitted_ref = request.form.get('gcash_reference', '').strip()
        if not digits:
            flash('Please enter a valid 11-digit GCash mobile number (e.g. 09171234567).', 'danger')
            return redirect(url_for('payments.gcash_checkout', gateway_txn_id=gateway_txn_id))
        if not submitted_ref or len(submitted_ref) < 6:
            flash('Please enter your GCash Reference Number (at least 6 characters).', 'danger')
            return redirect(url_for('payments.gcash_checkout', gateway_txn_id=gateway_txn_id))

        payment.gcash_mobile_number = digits
        payment.reference_no = submitted_ref
        payment.payment_status = 'Pending'
        payment.notes = f"Customer submitted GCash Ref #{submitted_ref} ({digits[:4]}***{digits[-3:]}) — Awaiting verification"
        order.payment_status = 'Pending'
        db.session.commit()
        flash(f'GCash Reference #{submitted_ref} submitted! Your payment is Pending verification by station staff.', 'info')
        return redirect(url_for('payments.gcash_checkout', gateway_txn_id=gateway_txn_id))

    if action != 'confirm':
        flash('Invalid payment verification action.', 'danger')
        return redirect(url_for('payments.gcash_checkout', gateway_txn_id=gateway_txn_id))

    # Block self-confirmation outside sandbox mode so production never falsely marks Paid
    if gateway_mode != 'sandbox':
        flash('Direct self-confirmation is disabled in production. Payments require staff or gateway webhook verification.', 'danger')
        return redirect(url_for('payments.gcash_checkout', gateway_txn_id=gateway_txn_id)), 403

    digits = _normalize_ph_mobile(request.form.get('gcash_mobile', ''))
    if not digits:
        flash('Please enter a valid 11-digit GCash mobile number (e.g. 09171234567).', 'danger')
        return redirect(url_for('payments.gcash_checkout', gateway_txn_id=gateway_txn_id))

    submitted_otp = request.form.get('otp_code', '').strip()
    expected_otp = session.get(otp_session_key, '')
    if not expected_otp or not submitted_otp or not hmac.compare_digest(submitted_otp, expected_otp):
        flash('Invalid or expired GCash verification OTP code. Payment was NOT confirmed.', 'danger')
        return redirect(url_for('payments.gcash_checkout', gateway_txn_id=gateway_txn_id))

    if abs(payment.amount - order.balance_due) > 0.01:
        flash('Payment amount mismatch detected. Verification aborted.', 'danger')
        return redirect(url_for('payments.gcash_checkout', gateway_txn_id=gateway_txn_id))

    gcash_ref = _generate_gcash_reference()
    _finalize_gcash_paid(payment, order, gcash_ref, mobile_digits=digits, source_note='Sandbox Verified')
    session.pop(otp_session_key, None)
    db.session.commit()

    flash(f'GCash payment confirmed! Ref #{gcash_ref}. Order #{order.order_number} is now marked Paid.', 'success')
    return redirect(url_for('payments.gcash_checkout', gateway_txn_id=gateway_txn_id))


@payments_bp.route('/gcash/staff-verify/<gateway_txn_id>', methods=['POST'])
@cashier_required
def gcash_staff_verify(gateway_txn_id):
    """Allow Admin or Cashier to legitimately confirm or reject a Pending GCash transfer in production."""
    user = get_current_user()
    payment = Payment.query.filter_by(gateway_transaction_id=gateway_txn_id).first_or_404()
    order = payment.order
    if not order:
        flash('Associated order record not found.', 'danger')
        return redirect(url_for('payments.index'))

    if payment.payment_status != 'Pending':
        flash(f'Transaction {gateway_txn_id} is already finalized ({payment.payment_status}).', 'info')
        return redirect(url_for('payments.gcash_checkout', gateway_txn_id=gateway_txn_id))

    decision = request.form.get('decision', 'confirm').strip()
    if decision == 'reject':
        reason = request.form.get('reason', 'GCash transfer not verified / not received.').strip()
        payment.payment_status = 'Failed'
        payment.verified_at = datetime.utcnow()
        payment.received_by = user.id
        payment.notes = f"Rejected by {user.full_name}: {reason}"
        if order.amount_paid <= 0:
            order.payment_status = 'Failed'
        db.session.commit()
        flash(f'GCash transaction {gateway_txn_id} marked as Failed.', 'warning')
        return redirect(url_for('payments.gcash_checkout', gateway_txn_id=gateway_txn_id))

    ref_no = (request.form.get('reference_no', '') or payment.reference_no or '').strip()
    if not ref_no or len(ref_no) < 6:
        flash('Please provide the verified GCash Reference Number (at least 6 characters) before confirming.', 'danger')
        return redirect(url_for('payments.gcash_checkout', gateway_txn_id=gateway_txn_id))

    if abs(payment.amount - order.balance_due) > 0.01:
        flash('Order balance mismatch detected. Cannot confirm.', 'danger')
        return redirect(url_for('payments.gcash_checkout', gateway_txn_id=gateway_txn_id))

    _finalize_gcash_paid(
        payment,
        order,
        ref_no,
        mobile_digits=payment.gcash_mobile_number,
        verified_by_user_id=user.id,
        source_note=f"Verified by {user.full_name}"
    )
    db.session.commit()
    flash(f'GCash payment verified by {user.full_name}! Order #{order.order_number} marked Paid.', 'success')
    return redirect(url_for('payments.gcash_checkout', gateway_txn_id=gateway_txn_id))


@payments_bp.route('/gcash/webhook', methods=['POST'])
def gcash_webhook():
    """
    Server-to-server webhook for live GCash payment gateway confirmation (GCASH_GATEWAY_MODE=live).
    Authenticated strictly via HMAC-SHA256 signature using GCASH_WEBHOOK_SECRET.
    """
    webhook_secret = (current_app.config.get('GCASH_WEBHOOK_SECRET') or '').strip()
    if not webhook_secret:
        return jsonify({'success': False, 'message': 'GCash webhook secret is not configured.'}), 503

    raw_body = request.get_data() or b''
    provided_sig = request.headers.get('X-Webhook-Signature', '').strip()
    expected_sig = hmac.new(webhook_secret.encode('utf-8'), raw_body, hashlib.sha256).hexdigest()

    if not provided_sig or not hmac.compare_digest(provided_sig, expected_sig):
        return jsonify({'success': False, 'message': 'Invalid webhook signature.'}), 401

    payload = request.get_json(silent=True) or {}
    gateway_txn_id = str(payload.get('gateway_transaction_id', '')).strip()
    status = str(payload.get('status', '')).strip().lower()
    reference_no = str(payload.get('reference_no', '')).strip()
    amount = payload.get('amount')

    if not gateway_txn_id:
        return jsonify({'success': False, 'message': 'Missing gateway_transaction_id.'}), 400

    payment = Payment.query.filter_by(gateway_transaction_id=gateway_txn_id).first()
    if not payment or not payment.order:
        return jsonify({'success': False, 'message': 'Payment session not found.'}), 404

    if payment.payment_status != 'Pending':
        return jsonify({'success': True, 'message': f'Already finalized: {payment.payment_status}'}), 200

    if status in ('paid', 'succeeded', 'success'):
        if amount is not None and abs(float(amount) - payment.amount) > 0.01:
            return jsonify({'success': False, 'message': 'Amount mismatch.'}), 400
        ref = reference_no or _generate_gcash_reference()
        _finalize_gcash_paid(payment, payment.order, ref, mobile_digits=payment.gcash_mobile_number, source_note='Webhook Verified')
        db.session.commit()
        return jsonify({'success': True, 'payment_status': 'Paid', 'reference_no': ref}), 200

    if status in ('failed', 'cancelled', 'expired'):
        payment.payment_status = 'Failed'
        payment.verified_at = datetime.utcnow()
        payment.notes = f"GCash Webhook Status: {status}"
        if payment.order.amount_paid <= 0:
            payment.order.payment_status = 'Failed'
        db.session.commit()
        return jsonify({'success': True, 'payment_status': 'Failed'}), 200

    return jsonify({'success': False, 'message': 'Unsupported webhook status.'}), 400


@payments_bp.route('/gcash/status/<gateway_txn_id>', methods=['GET'])
@role_required('customer', 'admin', 'cashier')
def gcash_status(gateway_txn_id):
    """Read-only JSON status check for a GCash transaction."""
    user = get_current_user()
    payment = Payment.query.filter_by(gateway_transaction_id=gateway_txn_id).first_or_404()
    if not _can_access_payment(user, payment):
        return jsonify({'success': False, 'message': 'Access restricted'}), 403

    return jsonify({
        'success': True,
        'gateway_transaction_id': payment.gateway_transaction_id,
        'payment_status': payment.payment_status,
        'reference_no': payment.reference_no,
        'amount': payment.amount,
        'order_id': payment.order_id,
        'order_payment_status': payment.order.payment_status if payment.order else None,
        'verified_at': payment.verified_at.isoformat() if payment.verified_at else None
    })
