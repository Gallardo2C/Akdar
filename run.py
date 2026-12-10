import os
from app import create_app

app = create_app()

if __name__ == '__main__':
    port = int(os.environ.get('PORT', 5000))
    debug = not app.config.get('IS_PRODUCTION', False)
    print(f"================================================================")
    print(f" WATER REFILLING SYSTEM")
    print(f" Commercial Station Management & Cashier Point of Sale (POS)")
    print(f" Running at: http://127.0.0.1:{port} (Production: {app.config.get('IS_PRODUCTION')})")
    print(f" Demo Accounts:")
    print(f"   Station Admin:       admin    / admin123")
    print(f"   Station Cashier:     cashier  / cashier123  (Direct POS access)")
    print(f"   Inventory Personnel: staff    / staff123    (Inventory & Stock)")
    print(f"   Delivery Personnel:  rider    / rider123")
    print(f"   Customer Portal:     customer / customer123 (GCash Online Ordering)")
    print(f"================================================================")
    app.run(host='0.0.0.0', port=port, debug=debug)
