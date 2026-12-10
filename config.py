import os

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

BASE_DIR = os.path.abspath(os.path.dirname(__file__))


def normalize_database_url(raw_url):
    """Normalize Render/Heroku postgres URLs to SQLAlchemy + psycopg v3 dialect."""
    if not raw_url:
        return f'sqlite:///{os.path.join(BASE_DIR, "water_station.db")}'

    url = raw_url.strip()
    if url.startswith('postgres://'):
        url = 'postgresql+psycopg://' + url[len('postgres://'):]
    elif url.startswith('postgresql://') and not url.startswith('postgresql+'):
        url = 'postgresql+psycopg://' + url[len('postgresql://'):]
    return url


class Config:
    FLASK_ENV = os.environ.get('FLASK_ENV', 'development').lower()
    IS_PRODUCTION = (FLASK_ENV == 'production') or (os.environ.get('RENDER', '').lower() == 'true')

    DEBUG = False if IS_PRODUCTION else (os.environ.get('FLASK_DEBUG', '0') == '1')
    TESTING = False

    SECRET_KEY = os.environ.get('SECRET_KEY') or ('' if IS_PRODUCTION else 'water-refilling-station-local-secret-key-2026')

    DATABASE_URL = os.environ.get('DATABASE_URL')
    SQLALCHEMY_DATABASE_URI = normalize_database_url(DATABASE_URL)
    SQLALCHEMY_TRACK_MODIFICATIONS = False

    SQLALCHEMY_ENGINE_OPTIONS = (
        {'pool_pre_ping': True, 'pool_recycle': 300}
        if SQLALCHEMY_DATABASE_URI.startswith('postgresql')
        else {}
    )

    # Session & Cookie Security
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = 'Lax'
    SESSION_COOKIE_SECURE = IS_PRODUCTION
    PREFERRED_URL_SCHEME = 'https' if IS_PRODUCTION else 'http'

    # Station Branding Defaults
    SYSTEM_BRAND = "Water Refilling System"
    STATION_NAME = "Water Refilling System"
    STATION_SUBTITLE = "Commercial Station Management & Point of Sale"
    STATION_ADDRESS = "Poblacion Ward II, Minglanilla, Cebu, Philippines 6046"
    STATION_CONTACT = "+63 (032) 272-8819 / 0917-555-9283"
    STATION_EMAIL = "operations@waterrefillingsystem.com"
    RECEIPT_HEADER = "WATER REFILLING SYSTEM"
    RECEIPT_FOOTER = "Thank you for your business! Clean, pure, and safe water every day."

    # GCash Online Payment Gateway Settings (never hardcode live secrets here)
    GCASH_GATEWAY_MODE = os.environ.get(
        'GCASH_GATEWAY_MODE',
        'merchant_qr' if IS_PRODUCTION else 'sandbox'
    ).strip().lower()
    GCASH_MERCHANT_NAME = os.environ.get('GCASH_MERCHANT_NAME', 'Water Refilling System')
    GCASH_MERCHANT_NUMBER = os.environ.get('GCASH_MERCHANT_NUMBER', '0917-555-9283')
    GCASH_API_URL = os.environ.get('GCASH_API_URL', '')
    GCASH_MERCHANT_ID = os.environ.get('GCASH_MERCHANT_ID', '')
    GCASH_PUBLIC_KEY = os.environ.get('GCASH_PUBLIC_KEY', '')
    GCASH_SECRET_KEY = os.environ.get('GCASH_SECRET_KEY', '')
    GCASH_WEBHOOK_SECRET = os.environ.get('GCASH_WEBHOOK_SECRET', '')

    MINGLANILLA_BARANGAYS = [
        "Cadulawan",
        "Calajo-an",
        "Camp 7",
        "Camp 8",
        "Cuanos",
        "Guindaruhan",
        "Linao",
        "Lipata",
        "Manduang",
        "Pakigne",
        "Poblacion Ward I",
        "Poblacion Ward II",
        "Tubod",
        "Tulay",
        "Tungkil",
        "Tungkop",
        "Vito"
    ]
