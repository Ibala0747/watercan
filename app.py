import logging
import os
import sys
from flask import Flask, render_template, request, redirect, url_for, flash, session
from werkzeug.exceptions import HTTPException
from werkzeug.middleware.proxy_fix import ProxyFix
from models import db, User, Order

logger = logging.getLogger(__name__)
_basedir = os.path.dirname(os.path.abspath(__file__))


def _running_on_vercel() -> bool:
    return bool(
        os.environ.get('VERCEL')
        or os.environ.get('VERCEL_URL')
        or os.environ.get('VERCEL_ENV')
        or os.environ.get('VERCEL_REGION')
    )


app = Flask(
    __name__,
    template_folder=os.path.join(_basedir, 'templates'),
    static_folder=os.path.join(_basedir, 'static'),
)
app.config['SECRET_KEY'] = os.environ.get('SECRET_KEY', 'super-secret-key-123')

# Trust X-Forwarded-* from Vercel edge (HTTPS, host, cookies)
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_port=1, x_prefix=1)

if _running_on_vercel():
    app.config['SESSION_COOKIE_SECURE'] = True
    app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'

# Use /tmp for SQLite on Vercel (writable); local DB next to app.py so cwd does not matter
if _running_on_vercel():
    app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:////tmp/app.db'
else:
    _db_path = os.path.join(_basedir, 'app.db').replace('\\', '/')
    app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///' + _db_path

app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
app.config['SQLALCHEMY_ENGINE_OPTIONS'] = {
    'connect_args': {'check_same_thread': False},
}

db.init_app(app)

with app.app_context():
    try:
        db.create_all()
    except Exception as e:
        print(f"Warning: db.create_all() failed: {e}")

@app.errorhandler(Exception)
def handle_exception(e):
    if isinstance(e, HTTPException):
        return e.get_response()
    import traceback

    logger.exception("Unhandled error: %s", e)
    traceback.print_exc(file=sys.stderr)
    if app.debug:
        return (
            f"<h1>Internal Server Error</h1><p>{str(e)}</p><pre>{traceback.format_exc()}</pre>",
            500,
        )
    # Show error type on Vercel preview to ease debugging (omit full traceback in HTML)
    if _running_on_vercel() and os.environ.get('VERCEL_ENV') != 'production':
        return (
            f"<h1>Internal Server Error</h1><p>{type(e).__name__}: {str(e)}</p>"
            f"<pre>{traceback.format_exc()}</pre>",
            500,
        )
    return "<h1>Internal Server Error</h1><p>Something went wrong.</p>", 500

@app.route('/')
def index():
    if 'user_id' in session:
        if session.get('role') == 'Owner':
            return redirect(url_for('owner_dashboard'))
        return redirect(url_for('customer_dashboard'))
    return redirect(url_for('login'))

@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        username = request.form.get('username')
        password = request.form.get('password')
        user = User.query.filter_by(username=username).first()
        if user and user.check_password(password):
            session['user_id'] = user.id
            session['role'] = user.role
            flash('Logged in successfully.', 'success')
            return redirect(url_for('index'))
        else:
            flash('Invalid username or password.', 'danger')
    return render_template('login.html')

@app.route('/register', methods=['GET', 'POST'])
def register():
    if request.method == 'POST':
        username = request.form.get('username')
        password = request.form.get('password')
        address = request.form.get('address')
        phone = request.form.get('phone')
        role = request.form.get('role', 'Customer')
        
        if User.query.filter_by(username=username).first():
            flash('Username already exists.', 'danger')
            return redirect(url_for('register'))
            
        new_user = User(username=username, address=address, phone=phone, role=role)
        new_user.set_password(password)
        db.session.add(new_user)
        db.session.commit()
        flash('Registration successful! Please login.', 'success')
        return redirect(url_for('login'))
    return render_template('register.html')

@app.route('/logout')
def logout():
    session.clear()
    flash('Logged out successfully.', 'success')
    return redirect(url_for('login'))

@app.route('/customer/dashboard', methods=['GET', 'POST'])
def customer_dashboard():
    if 'user_id' not in session or session.get('role') != 'Customer':
        return redirect(url_for('login'))
        
    user_id = session['user_id']
    if request.method == 'POST':
        quantity = int(request.form.get('quantity', 1))
        # Assuming Rs 40 per 20L can
        total_price = quantity * 40.0
        new_order = Order(user_id=user_id, quantity=quantity, total_price=total_price)
        db.session.add(new_order)
        db.session.commit()
        flash('Order placed successfully. Please complete your payment.', 'success')
        return redirect(url_for('payment', order_id=new_order.id))
        
    orders = Order.query.filter_by(user_id=user_id).order_by(Order.timestamp.desc()).all()
    return render_template('customer_dashboard.html', orders=orders)

@app.route('/payment/<int:order_id>', methods=['GET', 'POST'])
def payment(order_id):
    if 'user_id' not in session or session.get('role') != 'Customer':
        return redirect(url_for('login'))
        
    order = Order.query.get_or_404(order_id)
    # Ensure this user owns the order
    if order.user_id != session['user_id']:
        flash('Unauthorized array access.', 'danger')
        return redirect(url_for('customer_dashboard'))
        
    if request.method == 'POST':
        utr = request.form.get('utr')
        if utr == 'COD':
            order.payment_utr = 'COD'
            order.status = 'Confirmed'
            db.session.commit()
            flash('Order confirmed with Cash on Delivery. Waiting for delivery.', 'success')
            return redirect(url_for('customer_dashboard'))
        elif not utr or len(utr) != 12:
            flash('Please enter a valid 12-digit UTR/Transaction ID.', 'danger')
        else:
            order.payment_utr = utr
            db.session.commit()
            flash('Payment details submitted successfully. Waiting for owner to verify.', 'success')
            return redirect(url_for('customer_dashboard'))
            
    return render_template('payment.html', order=order)

@app.route('/owner/dashboard')
def owner_dashboard():
    if 'user_id' not in session or session.get('role') != 'Owner':
        return redirect(url_for('login'))
        
    orders = Order.query.order_by(Order.timestamp.desc()).all()
    
    from datetime import date
    today = date.today()
    total_cans_today = sum(o.quantity for o in orders if o.timestamp.date() == today)
    
    return render_template('owner_dashboard.html', orders=orders, total_cans_today=total_cans_today)

@app.route('/owner/verify_payment/<int:order_id>', methods=['POST'])
def verify_payment(order_id):
    if 'user_id' not in session or session.get('role') != 'Owner':
        return redirect(url_for('login'))
        
    order = Order.query.get_or_404(order_id)
    order.status = 'Confirmed'
    db.session.commit()
    flash(f'Payment for Order #{order.id} verified.', 'success')
    return redirect(url_for('owner_dashboard'))

@app.route('/owner/mark_delivered/<int:order_id>', methods=['POST'])
def mark_delivered(order_id):
    if 'user_id' not in session or session.get('role') != 'Owner':
        return redirect(url_for('login'))
        
    order = Order.query.get_or_404(order_id)
    order.status = 'Delivered'
    db.session.commit()
    flash(f'Order #{order.id} marked as Delivered.', 'success')
    return redirect(url_for('owner_dashboard'))

@app.route('/sw.js')
def sw():
    return app.send_static_file('sw.js')

if __name__ == '__main__':
    port = int(os.environ.get('PORT', '8000'))
    app.run(debug=True, host='0.0.0.0', port=port)
