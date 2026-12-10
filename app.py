import os
from flask import Flask, render_template, session, jsonify
from sqlalchemy import text
from werkzeug.middleware.proxy_fix import ProxyFix
from config import Config
from models import db, bcrypt, User, SystemSetting, migrate_database_schema, init_and_migrate_database
from seed_data import seed_database


def create_app(config_class=Config):
    app = Flask(__name__)
    app.config.from_object(config_class)

    # Enforce explicit SECRET_KEY in production
    if app.config.get('IS_PRODUCTION') and not app.config.get('SECRET_KEY'):
        raise RuntimeError(
            "SECRET_KEY environment variable must be set when running in production mode."
        )

    # Trust Render reverse proxy headers (X-Forwarded-Proto, X-Forwarded-For, X-Forwarded-Host)
    if app.config.get('IS_PRODUCTION'):
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_port=1)

    # Initialize extensions
    db.init_app(app)
    bcrypt.init_app(app)

    # Register Blueprints
    from routes.auth import auth_bp
    from routes.dashboard import dashboard_bp
    from routes.pos import pos_bp
    from routes.customers import customers_bp
    from routes.orders import orders_bp
    from routes.products import products_bp
    from routes.inventory import inventory_bp
    from routes.payments import payments_bp
    from routes.reports import reports_bp
    from routes.employees import employees_bp
    from routes.settings import settings_bp

    app.register_blueprint(auth_bp, url_prefix='/auth')
    app.register_blueprint(dashboard_bp)
    app.register_blueprint(pos_bp, url_prefix='/pos')
    app.register_blueprint(customers_bp, url_prefix='/customers')
    app.register_blueprint(orders_bp, url_prefix='/orders')
    app.register_blueprint(products_bp, url_prefix='/products')
    app.register_blueprint(inventory_bp, url_prefix='/inventory')
    app.register_blueprint(payments_bp, url_prefix='/payments')
    app.register_blueprint(reports_bp, url_prefix='/reports')
    app.register_blueprint(employees_bp, url_prefix='/employees')
    app.register_blueprint(settings_bp, url_prefix='/settings')

    # Template filters
    @app.template_filter('php')
    def php_currency(val):
        try:
            return f"₱{float(val):,.2f}"
        except (ValueError, TypeError):
            return "₱0.00"

    @app.template_filter('format_dt')
    def format_dt(dt, format='%b %d, %Y %I:%M %p'):
        if not dt:
            return '—'
        return dt.strftime(format)

    @app.template_filter('format_d')
    def format_d(d, format='%b %d, %Y'):
        if not d:
            return '—'
        return d.strftime(format)

    # Context processors
    @app.context_processor
    def inject_global_data():
        current_user = None
        user_id = session.get('user_id')
        if user_id:
            candidate = db.session.get(User, user_id)
            if candidate and candidate.is_active:
                current_user = candidate
            else:
                session.clear()

        # Dynamic station settings from DB or Config fallback
        station_name = SystemSetting.get_setting('station_name', app.config.get('STATION_NAME', 'Water Refilling System'))
        station_subtitle = SystemSetting.get_setting('station_subtitle', app.config.get('STATION_SUBTITLE', 'Commercial Management & Point of Sale'))
        station_address = SystemSetting.get_setting('station_address', app.config.get('STATION_ADDRESS', 'Poblacion Ward II, Minglanilla, Cebu'))
        station_contact = SystemSetting.get_setting('station_contact', app.config.get('STATION_CONTACT', '+63 (032) 272-8819'))
        station_email = SystemSetting.get_setting('station_email', app.config.get('STATION_EMAIL', ''))
        receipt_header = SystemSetting.get_setting('receipt_header', 'WATER REFILLING SYSTEM')
        receipt_footer = SystemSetting.get_setting('receipt_footer', 'Thank you for your business!')

        return {
            'current_user': current_user,
            'system_brand': 'Water Refilling System',
            'station_name': station_name,
            'station_subtitle': station_subtitle,
            'station_address': station_address,
            'station_contact': station_contact,
            'station_email': station_email,
            'receipt_header': receipt_header,
            'receipt_footer': receipt_footer
        }

    # Render Health-Check Endpoint (unauthenticated, checks DB connectivity)
    @app.route('/health')
    @app.route('/healthz')
    def health_check():
        try:
            db.session.execute(text('SELECT 1'))
            db_dialect = db.engine.dialect.name
            return jsonify({
                'status': 'healthy',
                'database': 'connected',
                'dialect': db_dialect
            }), 200
        except Exception as exc:
            return jsonify({
                'status': 'unhealthy',
                'database': 'error',
                'detail': str(exc) if not app.config.get('IS_PRODUCTION') else 'Database connection failed'
            }), 503

    # About Page / Specifications
    @app.route('/about')
    def about():
        return render_template('about.html')

    # Auto-initialize and safely migrate database schema on startup without overwriting records
    with app.app_context():
        db.create_all()
        migrate_database_schema(app)
        seed_database(app)
        init_and_migrate_database(app)

    return app


# Module-level WSGI application object for `gunicorn app:app`
app = create_app()

if __name__ == '__main__':
    port = int(os.environ.get('PORT', 5000))
    debug = not app.config.get('IS_PRODUCTION', False) and (os.environ.get('FLASK_DEBUG', '1') == '1')
    app.run(host='0.0.0.0', port=port, debug=debug)
