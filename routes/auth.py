from functools import wraps
from urllib.parse import urlparse
from flask import Blueprint, render_template, request, redirect, url_for, flash, session, jsonify, current_app
from models import db, User, Customer

auth_bp = Blueprint('auth', __name__)


def get_current_user():
    """Return active authenticated User from session or clear stale/disabled session."""
    user_id = session.get('user_id')
    if not user_id:
        return None
    user = db.session.get(User, user_id)
    if not user or not user.is_active:
        session.clear()
        return None
    # Keep session role/name synced with database record
    session['user_role'] = user.role
    session['user_name'] = user.full_name
    return user


def get_role_home_url(role):
    """Return default landing route for each system role."""
    if role == 'cashier':
        return url_for('pos.index')
    if role == 'inventory_personnel':
        return url_for('inventory.index')
    if role == 'rider':
        return url_for('orders.index')
    if role == 'customer':
        return url_for('orders.online_order')
    if role == 'admin':
        return url_for('dashboard.index')
    return url_for('auth.profile')


def _is_api_or_ajax_request():
    return (
        request.is_json
        or request.headers.get('X-Requested-With') == 'XMLHttpRequest'
        or request.form.get('is_ajax') == '1'
        or request.accept_mimetypes.best == 'application/json'
    )


def _is_safe_next_url(target):
    if not target:
        return False
    parsed = urlparse(target)
    return not parsed.netloc and not parsed.scheme and target.startswith('/') and not target.startswith('//')


def login_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        user = get_current_user()
        if not user:
            if _is_api_or_ajax_request():
                return jsonify({'success': False, 'message': 'Authentication required. Please log in.'}), 401
            flash('Please log in to access this page.', 'warning')
            return redirect(url_for('auth.login', next=request.path))
        return f(*args, **kwargs)
    return decorated_function


def role_required(*allowed_roles):
    """Enforce strict role-based access control on both HTML and JSON/AJAX endpoints."""
    def decorator(f):
        @wraps(f)
        def decorated_function(*args, **kwargs):
            user = get_current_user()
            if not user:
                if _is_api_or_ajax_request():
                    return jsonify({'success': False, 'message': 'Authentication required. Please log in.'}), 401
                flash('Please log in to access this page.', 'warning')
                return redirect(url_for('auth.login', next=request.path))

            if user.role not in allowed_roles:
                if _is_api_or_ajax_request():
                    return jsonify({'success': False, 'message': 'Access restricted: You do not have permission to perform this action.'}), 403
                flash('Access restricted: You do not have permission to access this module.', 'danger')
                return redirect(get_role_home_url(user.role))
            return f(*args, **kwargs)
        return decorated_function
    return decorator


def admin_required(f):
    return role_required('admin')(f)


def cashier_required(f):
    return role_required('admin', 'cashier')(f)


def inventory_personnel_required(f):
    return role_required('admin', 'inventory_personnel')(f)


def customer_required(f):
    return role_required('customer')(f)


@auth_bp.route('/login', methods=['GET', 'POST'])
def login():
    existing_user = get_current_user()
    if existing_user:
        return redirect(get_role_home_url(existing_user.role))

    if request.method == 'POST':
        username = request.form.get('username', '').strip()
        password = request.form.get('password', '')

        user = User.query.filter_by(username=username, is_active=True).first()
        if user and user.check_password(password):
            session['user_id'] = user.id
            session['username'] = user.username
            session['user_name'] = user.full_name
            session['user_role'] = user.role

            flash(f'Welcome back, {user.full_name}!', 'success')
            next_url = request.args.get('next') or request.form.get('next')
            if _is_safe_next_url(next_url):
                return redirect(next_url)

            return redirect(get_role_home_url(user.role))
        else:
            flash('Invalid username or password. Please try again.', 'danger')

    return render_template('auth/login.html')


@auth_bp.route('/register', methods=['GET', 'POST'])
def register():
    """Customer self-registration for online water ordering and account tracking."""
    existing_user = get_current_user()
    if existing_user:
        return redirect(get_role_home_url(existing_user.role))

    barangays = current_app.config.get('MINGLANILLA_BARANGAYS', [])

    if request.method == 'POST':
        username = request.form.get('username', '').strip().lower()
        full_name = request.form.get('full_name', '').strip()
        phone = request.form.get('phone', '').strip()
        barangay = request.form.get('barangay', '').strip()
        purok_street = request.form.get('purok_street', '').strip()
        landmark_notes = request.form.get('landmark_notes', '').strip()
        password = request.form.get('password', '')
        confirm_password = request.form.get('confirm_password', '')

        if not username or not full_name or not phone or not barangay or not purok_street or not password:
            flash('Please fill in all required registration fields.', 'danger')
            return render_template('auth/register.html', barangays=barangays)

        if len(password) < 6:
            flash('Password must be at least 6 characters long.', 'danger')
            return render_template('auth/register.html', barangays=barangays)

        if password != confirm_password:
            flash('Passwords do not match. Please re-enter.', 'danger')
            return render_template('auth/register.html', barangays=barangays)

        if User.query.filter_by(username=username).first():
            flash(f"Username '{username}' is already taken. Please choose another.", 'danger')
            return render_template('auth/register.html', barangays=barangays)

        customer = Customer(
            name=full_name,
            customer_type='Household',
            contact_number=phone,
            barangay=barangay,
            purok_street=purok_street,
            landmark_notes=landmark_notes,
            outstanding_balance=0.0,
            gallons_on_hand=0
        )
        db.session.add(customer)
        db.session.flush()

        user = User(
            username=username,
            full_name=full_name,
            role='customer',
            phone=phone,
            customer_id=customer.id,
            is_active=True
        )
        user.set_password(password)
        db.session.add(user)
        db.session.commit()

        session['user_id'] = user.id
        session['username'] = user.username
        session['user_name'] = user.full_name
        session['user_role'] = user.role

        flash(f'Welcome, {user.full_name}! Your customer account is ready for online ordering.', 'success')
        return redirect(url_for('orders.online_order'))

    return render_template('auth/register.html', barangays=barangays)


@auth_bp.route('/logout')
def logout():
    session.clear()
    flash('You have been successfully logged out.', 'info')
    return redirect(url_for('auth.login'))


@auth_bp.route('/profile', methods=['GET', 'POST'])
@login_required
def profile():
    user = get_current_user()
    barangays = current_app.config.get('MINGLANILLA_BARANGAYS', [])
    customer_profile = user.customer_profile if user.role == 'customer' else None

    if request.method == 'POST':
        full_name = request.form.get('full_name', '').strip()
        phone = request.form.get('phone', '').strip()
        current_password = request.form.get('current_password', '')
        new_password = request.form.get('new_password', '')

        if full_name:
            user.full_name = full_name
            session['user_name'] = full_name
        user.phone = phone

        if user.role == 'customer' and customer_profile:
            barangay = request.form.get('barangay', '').strip()
            purok_street = request.form.get('purok_street', '').strip()
            landmark_notes = request.form.get('landmark_notes', '').strip()
            if full_name:
                customer_profile.name = full_name
            if phone:
                customer_profile.contact_number = phone
            if barangay:
                customer_profile.barangay = barangay
            if purok_street:
                customer_profile.purok_street = purok_street
            customer_profile.landmark_notes = landmark_notes

        if new_password:
            if not current_password or not user.check_password(current_password):
                flash('Current password incorrect. Cannot change password.', 'danger')
                return render_template('auth/profile.html', user=user, customer_profile=customer_profile, barangays=barangays)
            if len(new_password) < 6:
                flash('New password must be at least 6 characters long.', 'danger')
                return render_template('auth/profile.html', user=user, customer_profile=customer_profile, barangays=barangays)
            user.set_password(new_password)
            flash('Password updated successfully.', 'success')

        db.session.commit()
        flash('Profile details updated successfully.', 'success')
        return redirect(url_for('auth.profile'))

    return render_template('auth/profile.html', user=user, customer_profile=customer_profile, barangays=barangays)
