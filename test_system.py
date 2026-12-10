import unittest
from datetime import date
from app import create_app
from models import db, User, Customer, Product, Order, Payment, InventoryItem, InventoryLog, SystemSetting

class SystemTestCase(unittest.TestCase):
    def setUp(self):
        self.app = create_app()
        self.client = self.app.test_client()
        self.ctx = self.app.app_context()
        self.ctx.push()

    def tearDown(self):
        self.ctx.pop()

    def test_database_seeded(self):
        user_count = User.query.count()
        customer_count = Customer.query.count()
        product_count = Product.query.count()
        order_count = Order.query.count()
        inv_count = InventoryItem.query.count()

        print(f"Users: {user_count}, Customers: {customer_count}, Products: {product_count}, Orders: {order_count}, Inventory: {inv_count}")
        self.assertGreaterEqual(user_count, 3)
        self.assertGreaterEqual(customer_count, 8)
        self.assertGreaterEqual(product_count, 5)
        self.assertGreaterEqual(order_count, 5)
        self.assertGreaterEqual(inv_count, 4)

    def test_login_flow_and_branding(self):
        # 1. Login page loads with new system branding
        res = self.client.get('/auth/login')
        self.assertEqual(res.status_code, 200)
        self.assertIn(b'Water Refilling System', res.data)

        # 2. Login with admin credentials
        login_res = self.client.post('/auth/login', data={
            'username': 'admin',
            'password': 'admin123'
        }, follow_redirects=True)
        self.assertEqual(login_res.status_code, 200)
        self.assertIn(b'Water Refilling System', login_res.data)

    def test_cashier_login_and_pos_access(self):
        # Login as Cashier
        login_res = self.client.post('/auth/login', data={
            'username': 'cashier',
            'password': 'cashier123'
        }, follow_redirects=True)
        self.assertEqual(login_res.status_code, 200)
        # Cashier is directed to POS interface
        self.assertIn(b'Point of Sale (POS) Register', login_res.data)

    def test_dashboard_and_modules(self):
        # Log in as admin
        self.client.post('/auth/login', data={'username': 'admin', 'password': 'admin123'})

        # Dashboard
        res = self.client.get('/')
        self.assertEqual(res.status_code, 200)
        self.assertIn(b'Water Refilling System', res.data)

        # POS Register
        res = self.client.get('/pos/')
        self.assertEqual(res.status_code, 200)
        self.assertIn(b'Point of Sale (POS) Register', res.data)

        # Customers
        res = self.client.get('/customers/')
        self.assertEqual(res.status_code, 200)
        self.assertIn(b'Customer Management', res.data)

        # Products Catalog
        res = self.client.get('/products/')
        self.assertEqual(res.status_code, 200)
        self.assertIn(b'Product Catalog Management', res.data)

        # Orders & Transactions
        res = self.client.get('/orders/')
        self.assertEqual(res.status_code, 200)
        self.assertIn(b'Orders & Transactions', res.data)

        # Payments
        res = self.client.get('/payments/')
        self.assertEqual(res.status_code, 200)

        # Receivables
        res = self.client.get('/payments/receivables')
        self.assertEqual(res.status_code, 200)

        # Inventory
        res = self.client.get('/inventory/')
        self.assertEqual(res.status_code, 200)

        # Reports
        res = self.client.get('/reports/')
        self.assertEqual(res.status_code, 200)

        # Employees Management (Admin)
        res = self.client.get('/employees/')
        self.assertEqual(res.status_code, 200)
        self.assertIn(b'Employee & User Access Control', res.data)

        # System Settings (Admin)
        res = self.client.get('/settings/')
        self.assertEqual(res.status_code, 200)
        self.assertIn(b'Station Configuration & System Settings', res.data)

    def test_role_based_access_control(self):
        # Login as Cashier
        self.client.post('/auth/login', data={'username': 'cashier', 'password': 'cashier123'})

        # Cashier should NOT be able to access Employee Management
        emp_res = self.client.get('/employees/', follow_redirects=True)
        self.assertEqual(emp_res.status_code, 200)
        self.assertIn(b'Access restricted', emp_res.data)

        # Cashier should NOT be able to access System Settings
        set_res = self.client.get('/settings/', follow_redirects=True)
        self.assertEqual(set_res.status_code, 200)
        self.assertIn(b'Access restricted', set_res.data)

    def test_walk_in_pos_transaction_flow(self):
        # 1. Login as Cashier
        self.client.post('/auth/login', data={'username': 'cashier', 'password': 'cashier123'})

        # Initial filled stock
        round_inv = InventoryItem.query.filter_by(item_code='INV-RND-5GAL').first()
        initial_filled = round_inv.filled_stock if round_inv else 0
        prod = Product.query.filter_by(code='REF-RND').first()

        # 2. Perform Walk-in counter sale (2 refills @ ₱25 = ₱50, cash tendered ₱100, change ₱50)
        # Customer registration is NOT required!
        res = self.client.post('/pos/checkout', data={
            'walk_in_name': 'Walk-in Customer (In-Store)',
            'product_id[]': [prod.id],
            'quantity[]': [2],
            'bottle_exchange[]': ['1'],
            'discount_type': 'none',
            'discount_value': 0,
            'payment_method': 'Cash',
            'amount_received': 100.00,
            'notes': 'Fast physical counter sale'
        }, follow_redirects=True)
        self.assertEqual(res.status_code, 200)

        # Check receipt generated
        self.assertIn(b'Official Store Receipt', res.data)
        self.assertIn(b'Change Given:', res.data)
        self.assertIn(b'50.00', res.data)

        # Check order record in database
        latest_order = Order.query.filter_by(order_type='Walk-in').order_by(Order.id.desc()).first()
        self.assertIsNotNone(latest_order)
        self.assertEqual(latest_order.total_amount, 50.00)
        self.assertEqual(latest_order.amount_received, 100.00)
        self.assertEqual(latest_order.change_given, 50.00)
        self.assertEqual(latest_order.delivery_status, 'Completed')
        self.assertEqual(latest_order.payment_status, 'Paid')

        # Check payment record created
        latest_payment = Payment.query.filter_by(order_id=latest_order.id).first()
        self.assertIsNotNone(latest_payment)
        self.assertEqual(latest_payment.amount, 50.00)

        # Check inventory was deducted
        if round_inv:
            db.session.refresh(round_inv)
            self.assertEqual(round_inv.filled_stock, initial_filled - 2)

    def test_full_delivery_and_container_workflow(self):
        # 1. Login as admin to register customer, create delivery order, and dispatch
        self.client.post('/auth/login', data={'username': 'admin', 'password': 'admin123'})

        # 2. Register a new customer
        cust_res = self.client.post('/customers/create', data={
            'name': 'Minglanilla Food Stop',
            'customer_type': 'Commercial / Eatery',
            'contact_number': '0929-111-9988',
            'barangay': 'Calajo-an',
            'purok_street': 'Sitio Tabucanal Highway',
            'landmark_notes': 'Beside 7-Eleven convenience store',
            'initial_gallons': 0,
            'initial_balance': 0.00
        }, follow_redirects=True)
        self.assertEqual(cust_res.status_code, 200)

        customer = Customer.query.filter_by(name='Minglanilla Food Stop').first()
        self.assertIsNotNone(customer)

        initial_gallons = customer.gallons_on_hand

        # 3. Create delivery order for customer (4 Round Gallon Refills @ P25 = P100)
        prod = Product.query.filter_by(code='REF-RND').first()
        rider = User.query.filter_by(role='rider').first()

        order_res = self.client.post('/orders/create', data={
            'customer_id': customer.id,
            'delivery_date': date.today().strftime('%Y-%m-%d'),
            'delivery_time_slot': 'Morning (8:00 AM - 12:00 NN)',
            'delivery_address': customer.full_address,
            'barangay': customer.barangay,
            'contact_number': customer.contact_number,
            'delivery_notes': 'Deliver to kitchen door',
            'assigned_staff_id': rider.id if rider else '',
            'product_id[]': [prod.id],
            'quantity[]': [4]
        }, follow_redirects=True)
        self.assertEqual(order_res.status_code, 200)

        order = Order.query.filter_by(customer_id=customer.id).order_by(Order.id.desc()).first()
        self.assertIsNotNone(order)
        self.assertEqual(order.total_amount, 100.00)
        self.assertEqual(order.delivery_status, 'Pending')

        # 4. Dispatch the order
        dispatch_res = self.client.post(f'/orders/{order.id}/status', data={
            'delivery_status': 'Dispatched',
            'assigned_staff_id': rider.id if rider else ''
        }, follow_redirects=True)
        self.assertEqual(dispatch_res.status_code, 200)
        db.session.refresh(order)
        self.assertEqual(order.delivery_status, 'Dispatched')

        # 5. Mark as Delivered with 3 empty containers returned and paid in full
        deliver_res = self.client.post(f'/orders/{order.id}/status', data={
            'delivery_status': 'Delivered',
            'empty_containers_returned': 3,
            'payment_option': 'cash_full',
            'payment_method': 'Cash on Delivery',
            'amount_collected': 100.00,
            'payment_reference': 'OR-TEST-01'
        }, follow_redirects=True)
        self.assertEqual(deliver_res.status_code, 200)

        db.session.refresh(order)
        db.session.refresh(customer)
        self.assertEqual(order.delivery_status, 'Delivered')
        self.assertEqual(order.payment_status, 'Paid')
        self.assertEqual(customer.gallons_on_hand, initial_gallons + 1)

    def test_refill_batch_production(self):
        self.client.post('/auth/login', data={'username': 'admin', 'password': 'admin123'})

        round_inv = InventoryItem.query.filter_by(item_code='INV-RND-5GAL').first()
        initial_empty = round_inv.empty_stock
        initial_filled = round_inv.filled_stock

        batch_qty = 2
        res = self.client.post('/inventory/refill-batch', data={
            'item_id': round_inv.id,
            'batch_quantity': batch_qty
        }, follow_redirects=True)
        self.assertEqual(res.status_code, 200)

        db.session.refresh(round_inv)
        self.assertEqual(round_inv.empty_stock, initial_empty - batch_qty)
        self.assertEqual(round_inv.filled_stock, initial_filled + batch_qty)

    def test_csv_export(self):
        self.client.post('/auth/login', data={'username': 'admin', 'password': 'admin123'})
        res = self.client.get('/reports/export-sales')
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.mimetype, 'text/csv')
        self.assertIn(b'Reference No.', res.data)

    def test_strict_rbac_cashier_rider_customer(self):
        # 1. Cashier RBAC: allowed POS/customers/payments, blocked from dashboard/inventory/reports/employees/settings/product-create
        self.client.post('/auth/login', data={'username': 'cashier', 'password': 'cashier123'})
        for blocked_url in ['/dashboard', '/inventory/', '/reports/', '/employees/', '/settings/']:
            res = self.client.get(blocked_url, follow_redirects=True)
            self.assertIn(b'Access restricted', res.data, f"Cashier should be blocked from {blocked_url}")

        # Cashier blocked on AJAX/API returns 403
        ajax_res = self.client.post('/products/create', data={'code': 'HACK', 'name': 'Hack', 'unit_price': 10}, headers={'X-Requested-With': 'XMLHttpRequest'})
        self.assertEqual(ajax_res.status_code, 403)

        # Cashier allowed on POS, customers, payments
        self.assertEqual(self.client.get('/pos/').status_code, 200)
        self.assertEqual(self.client.get('/customers/').status_code, 200)
        self.assertEqual(self.client.get('/payments/').status_code, 200)
        self.client.get('/auth/logout')

        # 2. Delivery Personnel (rider) RBAC
        rider = User.query.filter_by(role='rider').first()
        self.client.post('/auth/login', data={'username': 'rider', 'password': 'rider123'})
        for blocked_url in ['/dashboard', '/pos/', '/customers/', '/payments/', '/products/', '/inventory/', '/reports/', '/employees/', '/settings/', '/orders/create']:
            res = self.client.get(blocked_url, follow_redirects=True)
            self.assertIn(b'Access restricted', res.data, f"Rider should be blocked from {blocked_url}")

        # Rider can view /orders/ (scoped to assigned deliveries)
        orders_res = self.client.get('/orders/')
        self.assertEqual(orders_res.status_code, 200)

        # Rider cannot view a Walk-in POS order or an unassigned Delivery order
        walkin_order = Order.query.filter_by(order_type='Walk-in').first()
        if walkin_order:
            r_walkin = self.client.get(f'/orders/{walkin_order.id}', follow_redirects=True)
            self.assertIn(b'Access restricted', r_walkin.data)

        assigned_order = Order.query.filter_by(order_type='Delivery', assigned_staff_id=rider.id).first()
        if assigned_order:
            self.assertEqual(self.client.get(f'/orders/{assigned_order.id}').status_code, 200)
        self.client.get('/auth/logout')

        # 3. Customer RBAC
        cust_user = User.query.filter_by(role='customer').first()
        self.assertIsNotNone(cust_user)
        self.client.post('/auth/login', data={'username': cust_user.username, 'password': 'customer123'})
        for blocked_url in ['/dashboard', '/pos/', '/customers/', '/payments/receivables', '/inventory/', '/reports/', '/employees/', '/settings/', '/orders/create']:
            res = self.client.get(blocked_url, follow_redirects=True)
            self.assertIn(b'Access restricted', res.data, f"Customer should be blocked from {blocked_url}")

        # Customer allowed on catalog, online order, own orders, own payments, profile
        self.assertEqual(self.client.get('/products/').status_code, 200)
        self.assertEqual(self.client.get('/orders/online').status_code, 200)
        self.assertEqual(self.client.get('/orders/').status_code, 200)
        self.assertEqual(self.client.get('/payments/').status_code, 200)
        self.assertEqual(self.client.get('/auth/profile').status_code, 200)

        # Customer cannot view another customer's order
        other_order = Order.query.filter(Order.customer_id != cust_user.customer_id).first()
        if other_order:
            r_other = self.client.get(f'/orders/{other_order.id}', follow_redirects=True)
            self.assertIn(b'Access restricted', r_other.data)

    def test_gcash_only_online_payment_and_security(self):
        import re
        cust_user = User.query.filter_by(role='customer').first()
        self.client.post('/auth/login', data={'username': cust_user.username, 'password': 'customer123'})

        # 1. Online checkout page shows GCash only (no PayPal / Maya / Credit Card)
        online_page = self.client.get('/orders/online')
        self.assertEqual(online_page.status_code, 200)
        self.assertIn(b'GCash', online_page.data)
        self.assertNotIn(b'PayPal', online_page.data)
        self.assertNotIn(b'Maya', online_page.data)
        self.assertNotIn(b'Bank/Card', online_page.data)

        # 2. Reject non-GCash payment method on online checkout
        prod = Product.query.filter_by(code='REF-RND').first()
        bad_gw = self.client.post('/orders/online/checkout', data={
            'delivery_date': date.today().strftime('%Y-%m-%d'),
            'delivery_time_slot': 'Morning (8:00 AM - 12:00 NN)',
            'barangay': 'Linao',
            'contact_number': '09171234567',
            'delivery_address': 'Block 4 Lot 12',
            'payment_method': 'PayPal',
            'product_id[]': [prod.id],
            'quantity[]': [2]
        }, follow_redirects=True)
        self.assertIn(b'Only GCash is supported', bad_gw.data)

        # 3. Valid GCash-only online order checkout
        checkout_res = self.client.post('/orders/online/checkout', data={
            'delivery_date': date.today().strftime('%Y-%m-%d'),
            'delivery_time_slot': 'Morning (8:00 AM - 12:00 NN)',
            'barangay': 'Linao',
            'contact_number': '09171234567',
            'delivery_address': 'Block 4 Lot 12',
            'payment_method': 'GCash',
            'product_id[]': [prod.id],
            'quantity[]': [3]
        }, follow_redirects=True)
        self.assertEqual(checkout_res.status_code, 200)
        self.assertIn(b'GCash Online Checkout', checkout_res.data)

        order = Order.query.filter_by(customer_id=cust_user.customer_id, order_source='Online').order_by(Order.id.desc()).first()
        self.assertIsNotNone(order)
        self.assertEqual(order.total_amount, 75.00)
        self.assertEqual(order.payment_status, 'Pending')
        self.assertEqual(order.amount_paid, 0.0)

        payment = Payment.query.filter_by(order_id=order.id, payment_method='GCash').order_by(Payment.id.desc()).first()
        self.assertIsNotNone(payment)
        self.assertEqual(payment.payment_status, 'Pending')

        # 4. Security: forged signature is rejected with 403 and status stays Pending
        forged_res = self.client.post(f'/payments/gcash/verify/{payment.gateway_transaction_id}', data={
            'signature': 'forged-signature',
            'action': 'confirm',
            'gcash_mobile': '09171234567',
            'otp_code': '123456'
        })
        self.assertEqual(forged_res.status_code, 403)
        db.session.refresh(payment)
        self.assertEqual(payment.payment_status, 'Pending')

        # 5. Security: wrong OTP is rejected and status stays Pending
        wrong_otp = self.client.post(f'/payments/gcash/verify/{payment.gateway_transaction_id}', data={
            'signature': payment.verification_token,
            'action': 'confirm',
            'gcash_mobile': '09171234567',
            'otp_code': '000000'
        }, follow_redirects=True)
        self.assertIn(b'Invalid or expired GCash verification OTP', wrong_otp.data)
        db.session.refresh(payment)
        self.assertEqual(payment.payment_status, 'Pending')

        # 6. Simulate Failed payment -> updates Payment & Order to Failed
        fail_res = self.client.post(f'/payments/gcash/verify/{payment.gateway_transaction_id}', data={
            'signature': payment.verification_token,
            'action': 'fail',
            'fail_reason': 'Insufficient GCash wallet balance'
        }, follow_redirects=True)
        self.assertEqual(fail_res.status_code, 200)
        db.session.refresh(payment)
        db.session.refresh(order)
        self.assertEqual(payment.payment_status, 'Failed')
        self.assertEqual(order.payment_status, 'Failed')

        # 7. Retry payment -> initiates fresh Pending session -> Confirm with valid OTP -> Paid
        retry_res = self.client.post(f'/payments/gcash/initiate/{order.id}', follow_redirects=True)
        self.assertEqual(retry_res.status_code, 200)
        payment2 = Payment.query.filter_by(order_id=order.id, payment_status='Pending').order_by(Payment.id.desc()).first()
        self.assertIsNotNone(payment2)

        match = re.search(rb'id="demoOtpCode">(\d{6})<', retry_res.data)
        self.assertIsNotNone(match, "Expected server-generated OTP in checkout page")
        otp_code = match.group(1).decode('utf-8')

        confirm_res = self.client.post(f'/payments/gcash/verify/{payment2.gateway_transaction_id}', data={
            'signature': payment2.verification_token,
            'action': 'confirm',
            'gcash_mobile': '09171234567',
            'otp_code': otp_code
        }, follow_redirects=True)
        self.assertEqual(confirm_res.status_code, 200)
        self.assertIn(b'GCash Payment Verified', confirm_res.data)

        db.session.refresh(payment2)
        db.session.refresh(order)
        self.assertEqual(payment2.payment_status, 'Paid')
        self.assertIsNotNone(payment2.reference_no)
        self.assertIsNotNone(payment2.verified_at)
        self.assertEqual(order.payment_status, 'Paid')
        self.assertEqual(order.amount_paid, 75.00)

    def test_pos_gcash_and_rejects_bank_transfer(self):
        self.client.post('/auth/login', data={'username': 'cashier', 'password': 'cashier123'})
        prod = Product.query.filter_by(code='REF-RND').first()

        # POS rejects Bank Transfer / Maya / Card
        res_bad = self.client.post('/pos/checkout', data={
            'product_id[]': [prod.id],
            'quantity[]': [1],
            'payment_method': 'Bank Transfer'
        }, headers={'X-Requested-With': 'XMLHttpRequest'})
        self.assertEqual(res_bad.status_code, 400)

        # POS accepts GCash with valid reference number
        res_gcash = self.client.post('/pos/checkout', data={
            'walk_in_name': 'POS GCash Buyer',
            'product_id[]': [prod.id],
            'quantity[]': [2],
            'bottle_exchange[]': ['1'],
            'discount_type': 'none',
            'discount_value': 0,
            'payment_method': 'GCash',
            'gcash_reference': 'GC7001234567',
            'gcash_mobile': '09171234567'
        }, follow_redirects=True)
        self.assertEqual(res_gcash.status_code, 200)
        self.assertIn(b'GCash', res_gcash.data)

    def test_responsive_design_assets(self):
        self.client.post('/auth/login', data={'username': 'admin', 'password': 'admin123'})
        dash = self.client.get('/')
        self.assertIn(b'viewport', dash.data)
        self.assertIn(b'sidebarToggleBtn', dash.data)
        self.assertIn(b'sidebarCloseBtn', dash.data)
        self.assertIn(b'table-mobile-cards', dash.data)
        self.assertIn(b'border-end-md', dash.data)

        css_res = self.client.get('/static/css/style.css')
        self.assertEqual(css_res.status_code, 200)
        self.assertIn(b'@media (max-width: 991.98px)', css_res.data)
        self.assertIn(b'@media (max-width: 767.98px)', css_res.data)
        self.assertIn(b'.table-mobile-cards', css_res.data)

    def test_customer_registration_and_rider_delivery(self):
        # 1. Self-register a new customer
        reg_res = self.client.post('/auth/register', data={
            'full_name': 'Test Online Buyer',
            'phone': '09171112222',
            'barangay': 'Tungkop',
            'username': 'testbuyer_online',
            'purok_street': 'Phase 1 Lot 9',
            'landmark_notes': 'Blue gate',
            'password': 'password123',
            'confirm_password': 'password123'
        }, follow_redirects=True)
        self.assertEqual(reg_res.status_code, 200)
        self.assertIn(b'Online Water Ordering', reg_res.data)
        new_user = User.query.filter_by(username='testbuyer_online').first()
        self.assertIsNotNone(new_user)
        self.assertEqual(new_user.role, 'customer')
        self.assertIsNotNone(new_user.customer_id)

        # Clean up test user & customer after verifying
        cust = db.session.get(Customer, new_user.customer_id)
        db.session.delete(new_user)
        if cust:
            db.session.delete(cust)
        db.session.commit()

    def test_inventory_personnel_migration_and_rbac(self):
        # 1. Verify legacy 'staff' role was migrated to 'inventory_personnel' and no 'staff' role remains
        self.assertEqual(User.query.filter_by(role='staff').count(), 0)
        inv_user = User.query.filter_by(username='staff').first()
        self.assertIsNotNone(inv_user)
        self.assertEqual(inv_user.role, 'inventory_personnel')

        # 2. Login as Inventory Personnel -> redirects to Inventory module
        login_res = self.client.post('/auth/login', data={
            'username': 'staff',
            'password': 'staff123'
        }, follow_redirects=True)
        self.assertEqual(login_res.status_code, 200)
        self.assertIn(b'Gallon Container & Supplies Inventory', login_res.data)
        self.assertIn(b'Inventory Personnel', login_res.data)

        # 3. Allowed inventory & product monitoring & gallon audit report routes
        self.assertEqual(self.client.get('/inventory/').status_code, 200)
        self.assertEqual(self.client.get('/inventory/logs').status_code, 200)
        self.assertEqual(self.client.get('/products/').status_code, 200)
        audit_res = self.client.get('/reports/gallon-audit')
        self.assertEqual(audit_res.status_code, 200)
        self.assertNotIn(b'Customers with Station Gallons on Hand', audit_res.data)
        self.assertEqual(self.client.get('/auth/profile').status_code, 200)

        # 4. Can record stock addition & refill batch
        seal_item = InventoryItem.query.filter_by(item_code='SEAL-HEAT-SHRINK').first()
        initial_seals = seal_item.quantity_on_hand
        adj_res = self.client.post('/inventory/adjust', data={
            'item_id': seal_item.id,
            'action_type': 'Stock In',
            'quantity': 5,
            'notes': 'Inventory Personnel stock addition test'
        }, follow_redirects=True)
        self.assertEqual(adj_res.status_code, 200)
        db.session.refresh(seal_item)
        self.assertEqual(seal_item.quantity_on_hand, initial_seals + 5)

        # 5. Strictly blocked from Admin dashboard, financial reports, employees, settings, POS, payments, customers, orders, product mutations
        restricted_urls = [
            '/dashboard',
            '/reports/',
            '/reports/export-sales',
            '/employees/',
            '/settings/',
            '/pos/',
            '/customers/',
            '/payments/',
            '/payments/receivables',
            '/orders/',
            '/orders/create',
        ]
        for url in restricted_urls:
            res = self.client.get(url, follow_redirects=True)
            self.assertIn(b'Access restricted', res.data, f"Inventory Personnel should be blocked from {url}")

        # Blocked on API/AJAX mutations
        for api_url in ['/products/create', '/pos/checkout', '/payments/record', '/employees/create', '/settings/update']:
            api_res = self.client.post(api_url, data={}, headers={'X-Requested-With': 'XMLHttpRequest'})
            self.assertEqual(api_res.status_code, 403, f"Inventory Personnel AJAX POST should get 403 on {api_url}")

    def test_render_deployment_health_config_and_static(self):
        from config import Config, normalize_database_url
        import app as app_module

        # 1. Gunicorn entry-point `app:app` exists at module level
        self.assertIsNotNone(getattr(app_module, 'app', None))

        # 2. Health check endpoints return 200 without auth
        for ep in ['/health', '/healthz']:
            h = self.client.get(ep)
            self.assertEqual(h.status_code, 200)
            data = h.get_json()
            self.assertEqual(data['status'], 'healthy')
            self.assertEqual(data['database'], 'connected')

        # 3. Static files served cleanly
        css_res = self.client.get('/static/css/style.css')
        self.assertEqual(css_res.status_code, 200)
        css_res.close()
        js_res = self.client.get('/static/js/main.js')
        self.assertEqual(js_res.status_code, 200)
        js_res.close()

        # 4. PostgreSQL URL normalization for psycopg v3 and SQLite fallback
        self.assertTrue(normalize_database_url(None).startswith('sqlite:///'))
        self.assertEqual(
            normalize_database_url('postgres://user:pass@host:5432/dbname'),
            'postgresql+psycopg://user:pass@host:5432/dbname'
        )
        self.assertEqual(
            normalize_database_url('postgresql://user:pass@host:5432/dbname'),
            'postgresql+psycopg://user:pass@host:5432/dbname'
        )

        # 5. Production mode enforces explicit SECRET_KEY
        class ProdNoSecret(Config):
            IS_PRODUCTION = True
            SECRET_KEY = ''

        with self.assertRaises(RuntimeError):
            create_app(ProdNoSecret)

    def test_gcash_production_security_modes(self):
        import hmac, hashlib, json
        cust_user = User.query.filter_by(role='customer').first()
        prod = Product.query.filter_by(code='REF-RND').first()

        # Switch app config to production merchant_qr mode temporarily
        orig_mode = self.app.config.get('GCASH_GATEWAY_MODE')
        orig_secret = self.app.config.get('GCASH_WEBHOOK_SECRET')
        try:
            self.app.config['GCASH_GATEWAY_MODE'] = 'merchant_qr'
            self.client.post('/auth/login', data={'username': cust_user.username, 'password': 'customer123'})

            # Place online order
            self.client.post('/orders/online/checkout', data={
                'delivery_date': date.today().strftime('%Y-%m-%d'),
                'delivery_time_slot': 'Morning (8:00 AM - 12:00 NN)',
                'barangay': 'Linao',
                'contact_number': '09171234567',
                'delivery_address': 'Block 4 Lot 12',
                'payment_method': 'GCash',
                'product_id[]': [prod.id],
                'quantity[]': [2]
            })
            order = Order.query.filter_by(customer_id=cust_user.customer_id, order_source='Online').order_by(Order.id.desc()).first()
            payment = Payment.query.filter_by(order_id=order.id, payment_status='Pending').order_by(Payment.id.desc()).first()

            # In merchant_qr mode, checkout page must NOT render simulated OTP
            chk = self.client.get(f'/payments/gcash/checkout/{payment.gateway_transaction_id}')
            self.assertNotIn(b'demoOtpCode', chk.data)

            # Customer attempting self-confirm in merchant_qr mode is blocked (403)
            self_confirm = self.client.post(f'/payments/gcash/verify/{payment.gateway_transaction_id}', data={
                'signature': payment.verification_token,
                'action': 'confirm',
                'gcash_mobile': '09171234567',
                'otp_code': '123456'
            })
            self.assertEqual(self_confirm.status_code, 403)
            db.session.refresh(payment)
            self.assertEqual(payment.payment_status, 'Pending')

            # Customer submitting GCash reference keeps status Pending until verified
            sub_res = self.client.post(f'/payments/gcash/verify/{payment.gateway_transaction_id}', data={
                'signature': payment.verification_token,
                'action': 'submit_reference',
                'gcash_mobile': '09171234567',
                'gcash_reference': 'GC9988776655'
            }, follow_redirects=True)
            self.assertEqual(sub_res.status_code, 200)
            db.session.refresh(payment)
            db.session.refresh(order)
            self.assertEqual(payment.payment_status, 'Pending')
            self.assertEqual(order.payment_status, 'Pending')
            self.assertEqual(payment.reference_no, 'GC9988776655')

            # Customer CANNOT call staff verification endpoint
            cust_staff = self.client.post(f'/payments/gcash/staff-verify/{payment.gateway_transaction_id}', data={
                'decision': 'confirm',
                'reference_no': 'GC9988776655'
            }, follow_redirects=True)
            self.assertIn(b'Access restricted', cust_staff.data)
            db.session.refresh(payment)
            self.assertEqual(payment.payment_status, 'Pending')

            # Cashier CAN verify and confirm GCash payment
            self.client.get('/auth/logout')
            self.client.post('/auth/login', data={'username': 'cashier', 'password': 'cashier123'})
            staff_ok = self.client.post(f'/payments/gcash/staff-verify/{payment.gateway_transaction_id}', data={
                'decision': 'confirm',
                'reference_no': 'GC9988776655'
            }, follow_redirects=True)
            self.assertEqual(staff_ok.status_code, 200)
            db.session.refresh(payment)
            db.session.refresh(order)
            self.assertEqual(payment.payment_status, 'Paid')
            self.assertEqual(order.payment_status, 'Paid')

            # Test live webhook verification
            self.app.config['GCASH_GATEWAY_MODE'] = 'live'
            self.app.config['GCASH_WEBHOOK_SECRET'] = 'test-webhook-secret'
            self.client.get('/auth/logout')
            self.client.post('/auth/login', data={'username': cust_user.username, 'password': 'customer123'})
            self.client.post('/orders/online/checkout', data={
                'delivery_date': date.today().strftime('%Y-%m-%d'),
                'delivery_time_slot': 'Afternoon (1:00 PM - 5:00 PM)',
                'barangay': 'Linao',
                'contact_number': '09171234567',
                'delivery_address': 'Block 4 Lot 12',
                'payment_method': 'GCash',
                'product_id[]': [prod.id],
                'quantity[]': [1]
            })
            order2 = Order.query.filter_by(customer_id=cust_user.customer_id, order_source='Online').order_by(Order.id.desc()).first()
            payment2 = Payment.query.filter_by(order_id=order2.id, payment_status='Pending').order_by(Payment.id.desc()).first()

            body = json.dumps({
                'gateway_transaction_id': payment2.gateway_transaction_id,
                'status': 'paid',
                'reference_no': 'GCLIVE123456',
                'amount': payment2.amount
            }).encode('utf-8')

            bad_wh = self.client.post('/payments/gcash/webhook', data=body, content_type='application/json', headers={'X-Webhook-Signature': 'bad'})
            self.assertEqual(bad_wh.status_code, 401)

            good_sig = hmac.new(b'test-webhook-secret', body, hashlib.sha256).hexdigest()
            good_wh = self.client.post('/payments/gcash/webhook', data=body, content_type='application/json', headers={'X-Webhook-Signature': good_sig})
            self.assertEqual(good_wh.status_code, 200)
            db.session.refresh(payment2)
            db.session.refresh(order2)
            self.assertEqual(payment2.payment_status, 'Paid')
            self.assertEqual(order2.payment_status, 'Paid')
        finally:
            self.app.config['GCASH_GATEWAY_MODE'] = orig_mode
            self.app.config['GCASH_WEBHOOK_SECRET'] = orig_secret

if __name__ == '__main__':
    unittest.main()
