import secrets
from datetime import datetime, date
from flask import Blueprint, render_template, request, redirect, url_for, flash, session, current_app, jsonify
from sqlalchemy import func
from models import db, Order, OrderItem, Customer, Product, User, Payment, InventoryItem, InventoryLog, SystemSetting
from routes.auth import login_required, role_required, get_current_user, get_role_home_url
from routes.payments import create_gcash_payment_session

orders_bp = Blueprint('orders', __name__)

ALLOWED_DELIVERY_PAYMENT_METHODS = ['Cash on Delivery', 'Cash at Counter', 'GCash']


def generate_order_number():
    year = datetime.now().year
    seq = Order.query.filter(Order.order_number.like(f"WDMS-{year}-%")).count() + 1
    while Order.query.filter_by(order_number=f"WDMS-{year}-{seq:04d}").first():
        seq += 1
    return f"WDMS-{year}-{seq:04d}"


def generate_payment_number():
    year = datetime.now().year
    seq = Payment.query.count() + 1
    while Payment.query.filter_by(payment_number=f"PAY-{year}-{seq:04d}").first():
        seq += 1
    return f"PAY-{year}-{seq:04d}"


def _can_view_order(user, order):
    if not user or not order:
        return False
    if user.role in ['admin', 'cashier']:
        return True
    if user.role == 'rider':
        return order.order_type == 'Delivery' and order.assigned_staff_id == user.id
    if user.role == 'customer':
        return user.customer_id is not None and order.customer_id == user.customer_id
    return False


@orders_bp.route('/')
@role_required('admin', 'cashier', 'rider', 'customer')
def index():
    user = get_current_user()
    status = request.args.get('status', '').strip()
    date_filter = request.args.get('date', '').strip()
    rider_id = request.args.get('rider_id', '').strip()
    search = request.args.get('search', '').strip()
    order_type = request.args.get('order_type', '').strip()

    base_query = Order.query
    if user.role == 'rider':
        base_query = base_query.filter(Order.order_type == 'Delivery', Order.assigned_staff_id == user.id)
    elif user.role == 'customer':
        if user.customer_id:
            base_query = base_query.filter(Order.customer_id == user.customer_id)
        else:
            base_query = base_query.filter(Order.id == -1)

    query = base_query

    if order_type and order_type != 'all' and user.role not in ['rider', 'customer']:
        query = query.filter(Order.order_type == order_type)

    if status and status != 'all':
        if status == 'Completed':
            query = query.filter(Order.delivery_status.in_(['Delivered', 'Completed']))
        else:
            query = query.filter(Order.delivery_status == status)

    if date_filter:
        try:
            filter_date = datetime.strptime(date_filter, '%Y-%m-%d').date()
            query = query.filter(Order.delivery_date == filter_date)
        except ValueError:
            pass

    if rider_id and user.role in ['admin', 'cashier']:
        query = query.filter(Order.assigned_staff_id == int(rider_id))

    if search:
        search_filter = f"%{search}%"
        query = query.outerjoin(Customer).filter(
            (Order.order_number.ilike(search_filter)) |
            (Customer.name.ilike(search_filter)) |
            (Order.walk_in_customer_name.ilike(search_filter)) |
            (Order.barangay.ilike(search_filter)) |
            (Order.contact_number.ilike(search_filter))
        )

    orders = query.order_by(Order.created_at.desc()).all()
    riders = []
    if user.role in ['admin', 'cashier']:
        riders = User.query.filter(User.role.in_(['rider', 'admin']), User.is_active == True).all()

    # Role-scoped counts for quick filter tabs
    all_count = base_query.count()
    walkin_count = base_query.filter(Order.order_type == 'Walk-in').count()
    delivery_count = base_query.filter(Order.order_type != 'Walk-in').count()
    pending_count = base_query.filter(Order.delivery_status == 'Pending').count()
    dispatched_count = base_query.filter(Order.delivery_status == 'Dispatched').count()
    delivered_count = base_query.filter(Order.delivery_status.in_(['Delivered', 'Completed'])).count()
    cancelled_count = base_query.filter(Order.delivery_status == 'Cancelled').count()

    return render_template(
        'orders/index.html',
        orders=orders,
        selected_status=status or 'all',
        selected_type=order_type or 'all',
        selected_date=date_filter,
        selected_rider=rider_id,
        search=search,
        riders=riders,
        all_count=all_count,
        walkin_count=walkin_count,
        delivery_count=delivery_count,
        pending_count=pending_count,
        dispatched_count=dispatched_count,
        delivered_count=delivered_count,
        cancelled_count=cancelled_count
    )


@orders_bp.route('/create', methods=['GET', 'POST'])
@role_required('admin', 'cashier')
def create():
    customers = Customer.query.filter(Customer.is_active == True, Customer.customer_type != 'Walk-in').order_by(Customer.name.asc()).all()
    products = Product.query.filter_by(is_active=True).all()
    riders = User.query.filter(User.role.in_(['rider', 'admin']), User.is_active == True).all()
    barangays = current_app.config.get('MINGLANILLA_BARANGAYS', [])

    preselected_customer_id = request.args.get('customer_id', type=int)

    if request.method == 'POST':
        customer_id = request.form.get('customer_id', type=int)
        customer = db.session.get(Customer, customer_id)
        if not customer:
            flash('Invalid customer selected for delivery order.', 'danger')
            return redirect(url_for('orders.create'))

        delivery_date_str = request.form.get('delivery_date')
        try:
            delivery_date = datetime.strptime(delivery_date_str, '%Y-%m-%d').date() if delivery_date_str else date.today()
        except ValueError:
            delivery_date = date.today()

        delivery_time_slot = request.form.get('delivery_time_slot', 'Morning (8:00 AM - 12:00 NN)')
        delivery_address = request.form.get('delivery_address', customer.full_address).strip()
        barangay = request.form.get('barangay', customer.barangay).strip()
        contact_number = request.form.get('contact_number', customer.contact_number).strip()
        delivery_notes = request.form.get('delivery_notes', '').strip()
        assigned_staff_id = request.form.get('assigned_staff_id', type=int) or None

        product_ids = request.form.getlist('product_id[]')
        quantities = request.form.getlist('quantity[]')

        if not product_ids:
            flash('Please select at least one product for this delivery order.', 'warning')
            return redirect(url_for('orders.create', customer_id=customer_id))

        total_amount = 0.0
        total_containers = 0
        items_to_add = []

        for p_id_str, q_str in zip(product_ids, quantities):
            if not p_id_str or not q_str:
                continue
            p_id = int(p_id_str)
            qty = int(q_str)
            if qty <= 0:
                continue

            prod = db.session.get(Product, p_id)
            if prod and prod.is_active:
                subtotal = prod.unit_price * qty
                total_amount += subtotal
                if prod.category in ['Refill', 'New Container']:
                    total_containers += qty

                items_to_add.append(OrderItem(
                    product_id=prod.id,
                    product_name=prod.name,
                    quantity=qty,
                    unit_price=prod.unit_price,
                    subtotal=subtotal
                ))

        if not items_to_add:
            flash('Please specify valid product quantities.', 'warning')
            return redirect(url_for('orders.create', customer_id=customer_id))

        order = Order(
            order_number=generate_order_number(),
            customer_id=customer.id,
            order_type='Delivery',
            order_source='Station',
            delivery_address=delivery_address,
            barangay=barangay,
            contact_number=contact_number,
            order_date=datetime.utcnow(),
            delivery_date=delivery_date,
            delivery_time_slot=delivery_time_slot,
            delivery_notes=delivery_notes,
            assigned_staff_id=assigned_staff_id,
            created_by=session.get('user_id'),
            delivery_status='Pending',
            payment_status='Unpaid',
            total_amount=total_amount,
            amount_paid=0.0,
            containers_delivered=total_containers,
            empty_containers_returned=0
        )

        db.session.add(order)
        db.session.flush()

        for item in items_to_add:
            item.order_id = order.id
            db.session.add(item)

        db.session.commit()
        flash(f'Delivery Order #{order.order_number} successfully created for {customer.name}!', 'success')
        return redirect(url_for('orders.view', id=order.id))

    return render_template(
        'orders/create.html',
        customers=customers,
        products=products,
        riders=riders,
        barangays=barangays,
        preselected_customer_id=preselected_customer_id,
        today_date=date.today().strftime('%Y-%m-%d')
    )


@orders_bp.route('/online', methods=['GET'])
@role_required('customer', 'admin')
def online_order():
    """Customer online ordering portal with GCash-only online payment checkout."""
    user = get_current_user()
    products = Product.query.filter_by(is_active=True).order_by(Product.category.asc(), Product.name.asc()).all()
    categories = sorted(list(set(p.category for p in products)))
    barangays = current_app.config.get('MINGLANILLA_BARANGAYS', [])
    customer_profile = user.customer_profile if user.customer_id else None

    preselect_product_id = request.args.get('product_id', type=int)
    gcash_merchant_name = SystemSetting.get_setting('gcash_merchant_name', current_app.config.get('GCASH_MERCHANT_NAME', 'Water Refilling System'))
    gcash_account_number = SystemSetting.get_setting('gcash_account_number', current_app.config.get('GCASH_MERCHANT_NUMBER', '0917-555-9283'))

    recent_orders = []
    if customer_profile:
        recent_orders = Order.query.filter_by(customer_id=customer_profile.id).order_by(Order.created_at.desc()).limit(5).all()

    return render_template(
        'orders/online.html',
        products=products,
        categories=categories,
        barangays=barangays,
        customer_profile=customer_profile,
        preselect_product_id=preselect_product_id,
        gcash_merchant_name=gcash_merchant_name,
        gcash_account_number=gcash_account_number,
        recent_orders=recent_orders,
        today_date=date.today().strftime('%Y-%m-%d')
    )


@orders_bp.route('/online/checkout', methods=['POST'])
@role_required('customer', 'admin')
def online_checkout():
    """Process customer online order and exclusively initiate GCash online payment."""
    user = get_current_user()

    # Enforce GCash-only online payment
    payment_method = request.form.get('payment_method', 'GCash').strip()
    if payment_method != 'GCash':
        flash('Only GCash is supported for online payments. Other online payment methods are not accepted.', 'danger')
        return redirect(url_for('orders.online_order'))

    # Resolve customer strictly from authenticated customer profile
    customer = user.customer_profile if user.customer_id else None
    if not customer and user.role == 'admin':
        customer_id = request.form.get('customer_id', type=int)
        customer = db.session.get(Customer, customer_id) if customer_id else Customer.query.filter(Customer.customer_type != 'Walk-in').first()

    if not customer:
        flash('No customer profile linked to this account. Please update your profile.', 'danger')
        return redirect(url_for('auth.profile'))

    delivery_date_str = request.form.get('delivery_date')
    try:
        delivery_date = datetime.strptime(delivery_date_str, '%Y-%m-%d').date() if delivery_date_str else date.today()
    except ValueError:
        delivery_date = date.today()

    delivery_time_slot = request.form.get('delivery_time_slot', 'Morning (8:00 AM - 12:00 NN)').strip()
    delivery_address = request.form.get('delivery_address', customer.purok_street).strip()
    barangay = request.form.get('barangay', customer.barangay).strip()
    contact_number = request.form.get('contact_number', customer.contact_number).strip()
    delivery_notes = request.form.get('delivery_notes', '').strip()

    if not delivery_address or not barangay or not contact_number:
        flash('Please provide complete delivery address, barangay, and contact number.', 'danger')
        return redirect(url_for('orders.online_order'))

    product_ids = request.form.getlist('product_id[]')
    quantities = request.form.getlist('quantity[]')

    if not product_ids:
        flash('Your online order cart is empty. Please add at least one product.', 'warning')
        return redirect(url_for('orders.online_order'))

    total_amount = 0.0
    total_containers = 0
    items_to_add = []

    for p_id_str, q_str in zip(product_ids, quantities):
        if not p_id_str or not q_str:
            continue
        try:
            p_id = int(p_id_str)
            qty = int(q_str)
        except ValueError:
            continue
        if qty <= 0:
            continue

        prod = db.session.get(Product, p_id)
        if prod and prod.is_active:
            subtotal = round(prod.unit_price * qty, 2)
            total_amount += subtotal
            if prod.category in ['Refill', 'New Container']:
                total_containers += qty
            items_to_add.append(OrderItem(
                product_id=prod.id,
                product_name=prod.name,
                quantity=qty,
                unit_price=prod.unit_price,
                subtotal=subtotal
            ))

    if not items_to_add or total_amount <= 0:
        flash('Please select valid products and quantities greater than zero.', 'warning')
        return redirect(url_for('orders.online_order'))

    # Server-controlled initial statuses: payment starts Pending until GCash verification succeeds
    order = Order(
        order_number=generate_order_number(),
        customer_id=customer.id,
        order_type='Delivery',
        order_source='Online',
        delivery_address=delivery_address,
        barangay=barangay,
        contact_number=contact_number,
        order_date=datetime.utcnow(),
        delivery_date=delivery_date,
        delivery_time_slot=delivery_time_slot,
        delivery_notes=delivery_notes,
        assigned_staff_id=None,
        created_by=user.id,
        delivery_status='Pending',
        payment_status='Pending',
        total_amount=round(total_amount, 2),
        amount_paid=0.0,
        containers_delivered=total_containers,
        empty_containers_returned=0
    )
    db.session.add(order)
    db.session.flush()

    for item in items_to_add:
        item.order_id = order.id
        db.session.add(item)

    payment = create_gcash_payment_session(order, customer.id, contact_number)
    flash(f'Order #{order.order_number} created! Please complete your GCash payment to confirm payment status.', 'info')
    return redirect(url_for('payments.gcash_checkout', gateway_txn_id=payment.gateway_transaction_id))


@orders_bp.route('/<int:id>')
@role_required('admin', 'cashier', 'rider', 'customer')
def view(id):
    user = get_current_user()
    order = Order.query.get_or_404(id)
    if not _can_view_order(user, order):
        flash('Access restricted: You do not have permission to view this order.', 'danger')
        return redirect(get_role_home_url(user.role))

    riders = []
    if user.role == 'admin':
        riders = User.query.filter(User.role.in_(['rider', 'admin']), User.is_active == True).all()

    latest_gcash = Payment.query.filter_by(order_id=order.id, payment_method='GCash').order_by(Payment.id.desc()).first()
    return render_template('orders/view.html', order=order, riders=riders, latest_gcash=latest_gcash)


@orders_bp.route('/<int:id>/status', methods=['POST'])
@role_required('admin', 'rider')
def update_status(id):
    user = get_current_user()
    order = Order.query.get_or_404(id)

    # Delivery Personnel can ONLY manage Delivery orders assigned to them
    if user.role == 'rider':
        if order.order_type != 'Delivery' or order.assigned_staff_id != user.id:
            flash('Access restricted: You can only manage deliveries assigned to you.', 'danger')
            return redirect(url_for('orders.index'))

    new_status = request.form.get('delivery_status')
    current_user_id = user.id

    if new_status == 'Dispatched':
        if order.delivery_status != 'Pending':
            flash('Only pending orders can be dispatched.', 'warning')
            return redirect(url_for('orders.view', id=order.id))

        if user.role == 'admin':
            rider_id = request.form.get('assigned_staff_id', type=int)
            if rider_id:
                order.assigned_staff_id = rider_id
        order.delivery_status = 'Dispatched'

        # Deduct filled containers from inventory stock
        inv_round = InventoryItem.query.filter_by(item_code='INV-RND-5GAL').first()
        inv_slim = InventoryItem.query.filter_by(item_code='INV-SLM-5GAL').first()

        for item in order.items:
            if item.product and item.product.container_type == 'Round' and inv_round:
                inv_round.filled_stock = max(0, inv_round.filled_stock - item.quantity)
                db.session.add(InventoryLog(
                    item_id=inv_round.id,
                    action_type='Dispatched Delivery',
                    quantity_change=-item.quantity,
                    notes=f'Dispatched for Order #{order.order_number}',
                    performed_by=current_user_id
                ))
            elif item.product and item.product.container_type == 'Slim' and inv_slim:
                inv_slim.filled_stock = max(0, inv_slim.filled_stock - item.quantity)
                db.session.add(InventoryLog(
                    item_id=inv_slim.id,
                    action_type='Dispatched Delivery',
                    quantity_change=-item.quantity,
                    notes=f'Dispatched for Order #{order.order_number}',
                    performed_by=current_user_id
                ))

        db.session.commit()
        flash(f'Order #{order.order_number} marked as Out for Delivery / Dispatched.', 'info')

    elif new_status == 'Delivered':
        if order.delivery_status not in ['Pending', 'Dispatched']:
            flash('This order cannot be marked delivered in its current state.', 'warning')
            return redirect(url_for('orders.view', id=order.id))

        empties_returned = int(request.form.get('empty_containers_returned', 0) or 0)
        order.delivery_status = 'Delivered'
        order.delivered_at = datetime.utcnow()
        order.empty_containers_returned = empties_returned

        # Update customer gallon balance
        gallon_delta = order.containers_delivered - empties_returned
        order.customer.gallons_on_hand = max(0, order.customer.gallons_on_hand + gallon_delta)

        inv_round = InventoryItem.query.filter_by(item_code='INV-RND-5GAL').first()
        if inv_round:
            inv_round.empty_stock += empties_returned
            inv_round.loaned_stock = max(0, inv_round.loaned_stock + gallon_delta)
            db.session.add(InventoryLog(
                item_id=inv_round.id,
                action_type='Empties Returned',
                quantity_change=empties_returned,
                notes=f'Returned empties from delivery #{order.order_number}',
                performed_by=current_user_id
            ))

        # Only process payment collection if the order has not already been paid (e.g. online GCash)
        if order.payment_status != 'Paid':
            payment_option = request.form.get('payment_option', 'cash_full')
            payment_method = request.form.get('payment_method', 'Cash on Delivery').strip()
            amount_collected = float(request.form.get('amount_collected', 0.0) or 0.0)
            payment_reference = request.form.get('payment_reference', '').strip()

            if payment_method not in ALLOWED_DELIVERY_PAYMENT_METHODS:
                payment_method = 'Cash on Delivery'

            now_utc = datetime.utcnow()

            if payment_option == 'cash_full':
                collect_amt = order.balance_due
                order.payment_status = 'Paid'
                order.amount_paid = order.total_amount

                db.session.add(Payment(
                    payment_number=generate_payment_number(),
                    customer_id=order.customer_id,
                    order_id=order.id,
                    amount=collect_amt,
                    payment_method=payment_method,
                    payment_status='Paid',
                    gateway_transaction_id=f"GCASH-DEL-{secrets.token_hex(4).upper()}" if payment_method == 'GCash' else None,
                    verified_at=now_utc,
                    payment_date=now_utc,
                    reference_no=payment_reference,
                    notes=f'Payment for Order #{order.order_number}',
                    received_by=current_user_id
                ))

            elif payment_option == 'partial':
                order.amount_paid = round(order.amount_paid + amount_collected, 2)
                remaining_balance = max(0.0, order.total_amount - order.amount_paid)

                if amount_collected > 0:
                    db.session.add(Payment(
                        payment_number=generate_payment_number(),
                        customer_id=order.customer_id,
                        order_id=order.id,
                        amount=amount_collected,
                        payment_method=payment_method,
                        payment_status='Paid',
                        gateway_transaction_id=f"GCASH-DEL-{secrets.token_hex(4).upper()}" if payment_method == 'GCash' else None,
                        verified_at=now_utc,
                        payment_date=now_utc,
                        reference_no=payment_reference,
                        notes=f'Partial payment for Order #{order.order_number}',
                        received_by=current_user_id
                    ))

                if remaining_balance > 0:
                    order.payment_status = 'Partial'
                    order.customer.outstanding_balance += remaining_balance
                else:
                    order.payment_status = 'Paid'

            elif payment_option == 'credit':
                order.payment_status = 'Unpaid'
                order.customer.outstanding_balance += order.balance_due

        db.session.commit()
        flash(f'Order #{order.order_number} marked as Delivered! Container count & payment updated.', 'success')

    elif new_status == 'Cancelled':
        if user.role == 'rider':
            flash('Access restricted: Only Administrators can cancel orders.', 'danger')
            return redirect(url_for('orders.view', id=order.id))
        order.delivery_status = 'Cancelled'
        db.session.commit()
        flash(f'Order #{order.order_number} has been cancelled.', 'warning')

    return redirect(url_for('orders.view', id=order.id))


@orders_bp.route('/<int:id>/cancel', methods=['POST'])
@role_required('customer', 'admin')
def cancel_order(id):
    user = get_current_user()
    order = Order.query.get_or_404(id)

    if user.role == 'customer' and (not user.customer_id or order.customer_id != user.customer_id):
        flash('Access restricted: You can only cancel your own orders.', 'danger')
        return redirect(url_for('orders.index'))

    if order.delivery_status != 'Pending':
        flash('Only pending orders can be cancelled.', 'warning')
        return redirect(url_for('orders.view', id=order.id))

    if user.role == 'customer' and order.payment_status == 'Paid':
        flash('Paid orders cannot be self-cancelled. Please contact the water station.', 'warning')
        return redirect(url_for('orders.view', id=order.id))

    order.delivery_status = 'Cancelled'
    for p in order.payments:
        if p.payment_status == 'Pending':
            p.payment_status = 'Failed'
            p.verified_at = datetime.utcnow()
            p.notes = 'Order cancelled before GCash confirmation'
    if order.payment_status == 'Pending':
        order.payment_status = 'Failed'

    db.session.commit()
    flash(f'Order #{order.order_number} has been cancelled.', 'info')
    return redirect(url_for('orders.view', id=order.id))


@orders_bp.route('/<int:id>/receipt')
@role_required('admin', 'cashier', 'rider', 'customer')
def receipt(id):
    user = get_current_user()
    order = Order.query.get_or_404(id)
    if not _can_view_order(user, order):
        flash('Access restricted: You do not have permission to view this receipt.', 'danger')
        return redirect(get_role_home_url(user.role))

    if order.order_type == 'Walk-in':
        return redirect(url_for('pos.receipt', id=order.id))

    station_name = SystemSetting.get_setting('station_name', current_app.config.get('STATION_NAME', 'Water Refilling System'))
    station_address = SystemSetting.get_setting('station_address', current_app.config.get('STATION_ADDRESS', ''))
    station_contact = SystemSetting.get_setting('station_contact', current_app.config.get('STATION_CONTACT', ''))
    receipt_header = SystemSetting.get_setting('receipt_header', 'WATER REFILLING SYSTEM')

    return render_template(
        'orders/receipt.html',
        order=order,
        station_name=station_name,
        station_address=station_address,
        station_contact=station_contact,
        receipt_header=receipt_header
    )
