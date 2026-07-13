from flask import Flask
from sqlalchemy import func, text, or_
from sqlalchemy.orm import joinedload
from datetime import datetime, date, timedelta
from calendar import monthrange
from functools import wraps
import re
from collections import Counter
from config import Config
from models import (
    db,
    upgrade_schema,
    get_user_theme,
    normalize_theme,
)
from werkzeug.security import (
    generate_password_hash,
    check_password_hash
)
from models import Inventory
from models import User, Category, Product
from werkzeug.security import generate_password_hash
from flask import (
    render_template,
    request,
    redirect,
    session,
    url_for,
    Response
)
from models import (
    User,
    Category,
    Product,
    Sale,
    Customer,
    CustomerTransaction,
    Expense,
    DamagedItem,
    Log,
    Inventory,
    UserPagePermission
)

app = Flask(__name__)

def log_action(
    action,
    details="",
    log_type="SYSTEM"
):

    if "user_id" not in session:
        return

    log = Log(

        user_id=
        session["user_id"],

        action=
        action,

        details=
        details,

        type=
        log_type

    )

    db.session.add(log)

app.permanent_session_lifetime = timedelta(
    days=365
)
app.config["SECRET_KEY"] = "super-secret-key-change-me"
app.config.from_object(Config)
app.config["TEMPLATES_AUTO_RELOAD"] = True

db.init_app(app)


def build_forecast_totals(
    daily_income,
    daily_cogs,
    daily_expenses,
    days,
):
    income = round(daily_income * days, 2)
    cogs = round(daily_cogs * days, 2)
    expenses = round(daily_expenses * days, 2)
    net_profit = round(
        income - cogs - expenses,
        2,
    )
    return income, cogs, expenses, net_profit


def sale_unit_cost(sale):
    product_cost = 0.0
    if sale.product:
        product_cost = float(sale.product.cost_price or 0)

    stored_cost = getattr(sale, "cost_price", None)
    if stored_cost is not None:
        stored_cost = float(stored_cost)
        if stored_cost > 0:
            return stored_cost

    return product_cost


def inventory_unit_cost(item):
    if not item.product:
        return float(item.cost_price or 0)
    return float(
        item.product.cost_price
        or item.cost_price
        or 0
    )


def cleanup_orphan_inventory_items():
    removed = 0
    for item in Inventory.query.all():
        if not item.product:
            db.session.delete(item)
            removed += 1
    if removed:
        db.session.commit()
    return removed


def compute_sale_totals(sales):
    total_sales = 0.0
    total_cogs = 0.0
    cash_sales = 0.0
    credit_sales = 0.0

    for sale in sales:
        sell = float(sale.sell_price or 0)
        cost = sale_unit_cost(sale)

        total_sales += sell
        total_cogs += cost

        if sale.payment_method == "cash":
            cash_sales += sell
        else:
            credit_sales += sell

    total_profit = total_sales - total_cogs

    return {
        "total_sales": total_sales,
        "total_cogs": total_cogs,
        "total_profit": total_profit,
        "cash_sales": cash_sales,
        "credit_sales": credit_sales,
    }


def compute_customer_balances():
    total_customer_debt = 0.0
    customer_credit_balances = 0.0
    debtors_count = 0
    prepaid_count = 0
    top_debtor = None
    top_debt = 0.0

    for customer in active_customers_query().all():
        balance = float(customer.balance or 0)

        if balance < 0:
            debt = abs(balance)
            total_customer_debt += debt
            debtors_count += 1

            if debt > top_debt:
                top_debt = debt
                top_debtor = customer

        elif balance > 0:
            customer_credit_balances += balance
            prepaid_count += 1

    return {
        "total_customer_debt": total_customer_debt,
        "customer_credit_balances": customer_credit_balances,
        "debtors_count": debtors_count,
        "prepaid_count": prepaid_count,
        "top_debtor": top_debtor,
    }


def compute_inventory_value():
    inventory_value = 0.0
    inventory_items = (
        Inventory.query
        .options(joinedload(Inventory.product))
        .all()
    )
    out_of_stock_count = 0
    low_stock_count = 0

    for item in inventory_items:
        qty = int(item.quantity or 0)

        if qty <= 0:
            out_of_stock_count += 1
        elif qty <= 5:
            low_stock_count += 1

        if qty > 0:
            inventory_value += qty * inventory_unit_cost(item)

    low_stock = None
    if inventory_items:
        low_stock = min(
            inventory_items,
            key=lambda x: x.quantity,
        )

    return {
        "inventory_value": inventory_value,
        "inventory_items": inventory_items,
        "out_of_stock_count": out_of_stock_count,
        "low_stock_count": low_stock_count,
        "low_stock": low_stock,
    }


def compute_break_even(
    total_sales,
    total_profit,
    total_expenses,
    damaged_loss,
):
    fixed_costs = total_expenses + damaged_loss
    gross_margin = 0.0
    net_margin = 0.0
    break_even_sales = 0.0
    break_even_progress = 0.0
    break_even_available = False

    if total_sales > 0:
        gross_margin = total_profit / total_sales
        net_margin = (
            total_profit - total_expenses - damaged_loss
        ) / total_sales

    if gross_margin > 0 and fixed_costs > 0:
        break_even_sales = fixed_costs / gross_margin
        break_even_available = True
        break_even_progress = min(
            100,
            round((total_sales / break_even_sales) * 100, 1),
        )
    elif gross_margin > 0 and fixed_costs <= 0:
        break_even_sales = 0.0
        break_even_available = True
        break_even_progress = 100.0

    return {
        "fixed_costs": fixed_costs,
        "gross_margin": gross_margin,
        "net_margin": net_margin,
        "break_even_sales": break_even_sales,
        "break_even_progress": break_even_progress,
        "break_even_available": break_even_available,
    }


def sale_gross_profit(sale):
    return float(sale.sell_price or 0) - sale_unit_cost(sale)


DELETED_PRODUCT_LABEL = "منتج محذوف"


def sale_product_name(sale):
    if sale.product:
        return sale.product.name
    return DELETED_PRODUCT_LABEL


def sale_product_category_name(sale):
    if sale.product and sale.product.category:
        return sale.product.category.name
    return "غير مصنف"


def active_customers_query(query=None):
    if query is None:
        query = Customer.query
    return query.filter(
        or_(
            Customer.is_active == True,
            Customer.is_active.is_(None),
        )
    )


def get_active_customer(customer_id):
    return active_customers_query().filter_by(
        id=customer_id
    ).first_or_404()


def is_sale_active(sale):
    return not getattr(sale, "voided", False)


def active_sales_query(query=None):
    if query is None:
        query = Sale.query
    return query.filter(
        or_(
            Sale.voided == False,
            Sale.voided.is_(None),
        )
    )


def apply_sale_date_range(
    query,
    from_date,
    to_date,
):
    if from_date:
        query = query.filter(
            Sale.created_at
            >= datetime.strptime(
                from_date,
                "%Y-%m-%d",
            )
        )

    if to_date:
        query = query.filter(
            Sale.created_at
            <
            datetime.strptime(
                to_date,
                "%Y-%m-%d",
            )
            + timedelta(days=1)
        )

    return query


def resolve_report_period(
    period,
    from_date,
    to_date,
):
    today = date.today()

    if not period:
        period = "month"

    if period == "today":
        from_date = today.strftime("%Y-%m-%d")
        to_date = from_date

    elif period == "week":
        start = today - timedelta(days=6)
        from_date = start.strftime("%Y-%m-%d")
        to_date = today.strftime("%Y-%m-%d")

    elif period == "month":
        start = today.replace(day=1)
        from_date = start.strftime("%Y-%m-%d")
        to_date = today.strftime("%Y-%m-%d")

    elif period == "30days":
        start = today - timedelta(days=29)
        from_date = start.strftime("%Y-%m-%d")
        to_date = today.strftime("%Y-%m-%d")

    elif period == "year":
        start = date(today.year, 1, 1)
        from_date = start.strftime("%Y-%m-%d")
        to_date = today.strftime("%Y-%m-%d")

    elif period == "custom":
        if not from_date and not to_date:
            start = today.replace(day=1)
            from_date = start.strftime("%Y-%m-%d")
            to_date = today.strftime("%Y-%m-%d")
            period = "month"

    else:
        start = today.replace(day=1)
        from_date = start.strftime("%Y-%m-%d")
        to_date = today.strftime("%Y-%m-%d")
        period = "month"

    return period, from_date, to_date


def void_sale_record(sale):
    inventory = Inventory.query.filter_by(
        product_id=sale.product_id
    ).first()

    if inventory:
        inventory.quantity += 1

    if (
        sale.payment_method == "credit"
        and sale.customer_id
    ):
        customer = Customer.query.get(
            sale.customer_id
        )

        if customer:
            customer.balance += sale.sell_price

            transaction = CustomerTransaction(
                customer_id=customer.id,
                amount=sale.sell_price,
                transaction_type="void",
                description="إلغاء عملية بيع",
            )

            db.session.add(transaction)

    sale.voided = True


with app.app_context():

    upgrade_schema(db)

    admin = User.query.filter_by(
        username="admin"
    ).first()

    if not admin:

        admin = User(
            username="admin",
            password=generate_password_hash(
                "admin123"
            ),
            role="admin"
        )

        db.session.add(admin)

        db.session.commit()

        print("Admin created")

def admin_required(f):

    @wraps(f)
    def decorated(*args, **kwargs):

        if session.get("role") != "admin":
            return redirect(url_for("home"))

        return f(*args, **kwargs)

    return decorated


APP_PAGES = {
    "home": {
        "label": "الرئيسية",
        "url": "/home",
        "icon": "🏠",
    },
    "customers": {
        "label": "حسابات الدين",
        "url": "/customers",
        "icon": "💳",
    },
    "inventory": {
        "label": "المخزون",
        "url": "/inventory",
        "icon": "📦",
    },
    "products": {
        "label": "المنتجات",
        "url": "/products",
        "icon": "🛒",
    },
    "categories": {
        "label": "التصنيفات",
        "url": "/categories",
        "icon": "⚙️",
    },
    "expenses": {
        "label": "المصروفات",
        "url": "/expenses",
        "icon": "💸",
    },
    "damaged": {
        "label": "التالف",
        "url": "/damaged",
        "icon": "🗑️",
    },
    "logs": {
        "label": "السجل الكامل",
        "url": "/logs",
        "icon": "📋",
    },
    "sales_history": {
        "label": "سجل المبيعات",
        "url": "/sales-history",
        "icon": "📜",
    },
    "statistics": {
        "label": "الإحصائيات",
        "url": "/statistics",
        "icon": "📊",
    },
    "accounting": {
        "label": "المحاسبة",
        "url": "/accounting",
        "icon": "📈",
    },
    "audit": {
        "label": "الجرد",
        "url": "/audit",
        "icon": "📦",
    },
}

APP_PAGE_KEYS = list(APP_PAGES.keys())

DEFAULT_EMPLOYEE_PAGES = [
    "home",
    "customers",
    "inventory",
]


def get_user_allowed_pages(user_id):
    user = User.query.get(user_id)

    if not user:
        return []

    return user.get_page_keys(APP_PAGE_KEYS)


def user_can_access_page(user_id, page_key, role=None):
    if role == "admin" or session.get("role") == "admin":
        return True

    if page_key not in APP_PAGE_KEYS:
        return False

    return page_key in get_user_allowed_pages(user_id)


def access_required(page_key):

    def decorator(f):

        @wraps(f)
        def decorated(*args, **kwargs):

            if "user_id" not in session:
                return redirect(url_for("login"))

            if user_can_access_page(
                session["user_id"],
                page_key,
                session.get("role")
            ):
                return f(*args, **kwargs)

            allowed = get_user_allowed_pages(
                session["user_id"]
            )

            for key in allowed:
                if key != page_key and key in APP_PAGES:
                    return redirect(
                        APP_PAGES[key]["url"]
                    )

            return redirect(url_for("logout"))

        return decorated

    return decorator


def validate_username(username):
    username = (username or "").strip()

    if len(username) < 3 or len(username) > 100:
        return None, "اسم المستخدم يجب أن يكون بين 3 و 100 حرف"

    if not re.match(
        r"^[a-zA-Z0-9_\u0600-\u06FF]+$",
        username
    ):
        return None, "اسم المستخدم يحتوي على أحرف غير مسموحة"

    return username, None


def validate_password(password, required=True):
    password = password or ""

    if not password:
        if required:
            return None, "كلمة المرور مطلوبة"
        return None, None

    if len(password) < 6:
        return None, "كلمة المرور يجب أن تكون 6 أحرف على الأقل"

    return password, None


def count_admins(exclude_user_id=None):
    query = User.query.filter_by(
        role="admin",
        is_active=True,
    )

    if exclude_user_id:
        query = query.filter(
            User.id != exclude_user_id
        )

    return query.count()


@app.context_processor
def inject_page_access():
    if "user_id" not in session:
        return {
            "allowed_pages": set(),
            "app_pages": APP_PAGES,
            "is_admin_user": False,
            "current_theme": "dark",
        }

    if session.get("role") == "admin":
        return {
            "allowed_pages": set(APP_PAGE_KEYS),
            "app_pages": APP_PAGES,
            "is_admin_user": True,
            "current_theme": normalize_theme(
                session.get("theme")
            ),
        }

    return {
        "allowed_pages": set(
            get_user_allowed_pages(
                session["user_id"]
            )
        ),
        "app_pages": APP_PAGES,
        "is_admin_user": False,
        "current_theme": normalize_theme(
            session.get("theme")
        ),
    }


@app.context_processor
def inject_template_helpers():
    return {
        "sale_product_name": sale_product_name,
        "sale_unit_cost": sale_unit_cost,
        "sale_gross_profit": sale_gross_profit,
    }


@app.route("/theme/toggle", methods=["POST"])
def toggle_theme():

    if "user_id" not in session:
        return redirect(url_for("login"))

    user = User.query.get(
        session["user_id"]
    )

    if user:
        user.theme = (
            "light"
            if get_user_theme(user) == "dark"
            else "dark"
        )
        session["theme"] = user.theme
        db.session.commit()

    return redirect(
        request.referrer or url_for("home")
    )


@app.before_request
def load_user_theme():

    if "user_id" not in session:
        return

    if "theme" in session:
        return

    user = User.query.get(
        session["user_id"]
    )

    if user:
        session["theme"] = get_user_theme(user)


@app.route("/")
def index():

    if "user_id" not in session:
        return redirect(url_for("login"))

    return redirect(url_for("home"))

@app.route("/logout")
def logout():
    log_action(
        "تسجيل خروج",
        session.get(
            "username",
            ""
        ),
        "LOGIN"
    )

    db.session.commit()
    session.clear()

    return redirect(url_for("login"))

@app.route("/home")
@access_required("home")
def home():

    categories = Category.query.all()

    today = datetime.now()
    start = datetime(
        today.year,
        today.month,
        today.day
    )

    sales = (
        active_sales_query()
        .filter(Sale.created_at >= start)
        .order_by(Sale.created_at.desc())
        .all()
    )

    total_sales = 0
    total_profit = 0
    cash_sales = 0
    credit_sales = 0

    for sale in sales:

        total_sales += sale.sell_price

        if sale.product:
            total_profit += sale_gross_profit(sale)

        if sale.payment_method == "cash":
            cash_sales += sale.sell_price
        else:
            credit_sales += sale.sell_price

    inventory_items = Inventory.query.all()

    recent_sales = (
        active_sales_query()
        .order_by(
            Sale.created_at.desc()
        )
        .limit(5)
        .all()
    )

    inventory_map = {
        item.product_id: item.quantity
        for item in inventory_items
    }

    product_sales = Counter(
        sale.product_id
        for sale in active_sales_query().all()
        if sale.product_id
    )

    top_quick_products = []
    seen_product_ids = set()

    for product_id, sales_count in product_sales.most_common(3):
        product = Product.query.get(product_id)
        if not product:
            continue
        seen_product_ids.add(product_id)
        top_quick_products.append({
            "product": product,
            "sales_count": sales_count,
            "stock": inventory_map.get(product_id, 0),
        })

    if len(top_quick_products) < 3:
        for product in Product.query.order_by(Product.name).all():
            if product.id in seen_product_ids:
                continue
            stock = inventory_map.get(product.id, 0)
            if stock <= 0:
                continue
            top_quick_products.append({
                "product": product,
                "sales_count": 0,
                "stock": stock,
            })
            seen_product_ids.add(product.id)
            if len(top_quick_products) >= 3:
                break

    return render_template(
        "home.html",
        categories=categories,
        recent_sales=recent_sales,
        inventory_items=inventory_items,
        top_quick_products=top_quick_products,
        total_transactions=len(sales),
        total_sales=round(total_sales, 2),
        total_profit=round(total_profit, 2),
        cash_sales=round(cash_sales, 2),
        credit_sales=round(credit_sales, 2),
        average_sale=(
            round(total_sales / len(sales), 2)
            if sales
            else 0
        ),
    )

@app.route("/login", methods=["GET", "POST"])
def login():

    if request.method == "POST":

        username = request.form.get("username")
        password = request.form.get("password")

        user = User.query.filter_by(
            username=username
        ).first()

        if user and user.is_active and check_password_hash(
            user.password,
            password
        ):

            session["user_id"] = user.id
            session["username"] = user.username
            session["role"] = user.role
            session["theme"] = get_user_theme(user)
            session.permanent = True
            log_action(
                "تسجيل دخول",
                user.username,
                "LOGIN"
            )

            db.session.commit()

            return redirect(url_for("home"))

        if user and not user.is_active:
            return render_template(
                "login.html",
                error="تم إيقاف هذا الحساب"
            )

        log = Log(

            user_id=None,

            action="فشل تسجيل الدخول",

            details=username,

            type="SECURITY"

        )

        db.session.add(log)

        db.session.commit()
        return render_template(
            "login.html",
            error="اسم المستخدم أو كلمة المرور غير صحيحة"
        )

    return render_template("login.html")

@app.route("/categories")
@access_required("categories")
def categories():

    categories = Category.query.all()

    return render_template(
        "categories.html",
        categories=categories
    )


@app.route(
    "/categories/add",
    methods=["POST"]
)
@access_required("categories")
def add_category():

    name = request.form.get("name")

    icon = request.form.get("icon")

    if name:

        category = Category(
            name=name,
            icon=icon or "📦"
        )
        log_action(
            "إضافة تصنيف",
            category.name,
            "CATEGORY"
        )
        db.session.add(category)
        db.session.commit()

    return redirect("/categories")


@app.route("/products")
@access_required("products")
def products():

    products = Product.query.all()

    categories = Category.query.all()

    category_stats = {}

    for category in categories:

        category_stats[category.id] = {
            "products": 0
        }

    for product in products:

        if product.category_id in category_stats:

            category_stats[
                product.category_id
            ]["products"] += 1

    return render_template(
        "products.html",
        products=products,
        categories=categories,
        category_stats=category_stats
    )


@app.route(
    "/products/add",
    methods=["POST"]
)
@access_required("products")
def add_product():

    product = Product(
        name=request.form.get("name"),

        sell_price=float(
            request.form.get("price")
        ),

        cost_price=float(
            request.form.get("cost_price")
        ),

        category_id=int(
            request.form.get("category_id")
        )
    )

    db.session.add(product)

    log_action(
        "إضافة منتج",
        f"{product.name} | بيع:{product.sell_price} | تكلفة:{product.cost_price}",
        "PRODUCT"
    )

    db.session.commit()

    return redirect("/products")


@app.route("/category/<int:category_id>")
@access_required("home")
def category_products(category_id):

    category = Category.query.get_or_404(
        category_id
    )

    products = Product.query.filter_by(
        category_id=category_id
    ).all()

    inventory_map = {}

    for product in products:
        inventory = Inventory.query.filter_by(
            product_id=product.id
        ).first()

        inventory_map[product.id] = (
            inventory.quantity
            if inventory
            else 0
        )

    return render_template(
        "category_products.html",
        category=category,
        products=products,
        inventory_map=inventory_map
    )

@app.route(
    "/sale/<int:product_id>",
    methods=["POST"]
)
def make_sale(product_id):
    from datetime import datetime

    print(
        "SALE EXECUTED",
        product_id,
        datetime.now()
    )

    if "user_id" not in session:
        return redirect(url_for("login"))

    product = Product.query.get_or_404(
        product_id
    )
    inventory = Inventory.query.filter_by(
        product_id=product.id
    ).first()

    if not inventory or inventory.quantity <= 0:
        return """
        <script>
            alert('المنتج غير متوفر بالمخزون');
            window.history.back();
        </script>
        """
    sale = Sale(
        product_id=product.id,
        user_id=session["user_id"],
        sell_price=float(
            request.form.get(
                "sell_price"
            )
        ),
        cost_price=product.cost_price,
        payment_method="cash",
        voided=False,
    )

    db.session.add(sale)
    inventory.quantity -= 1
    db.session.commit()

    return render_template(
        "sale_success.html",
        product=product,
        sale=sale,
        sale_id=sale.id
    )

@app.route("/undo-sale/<int:sale_id>")
def undo_sale(sale_id):

    if "user_id" not in session:
        return redirect(url_for("login"))

    sale = Sale.query.get_or_404(
        sale_id
    )

    if sale.voided:
        return redirect("/home")

    void_sale_record(sale)
    log_action(
        "تراجع عن بيع",
        f"{sale_product_name(sale)} - {sale.sell_price} د.أ",
        "SECURITY",
    )

    db.session.commit()

    return redirect("/home")

@app.route("/inventory")
@access_required("inventory")
def inventory():

    cleanup_orphan_inventory_items()

    inventory_items = Inventory.query.all()

    products = Product.query.all()

    categories = Category.query.all()

    total_items = 0

    total_quantity = 0

    total_cost = 0

    total_profit = 0

    category_stats = {}

    for category in categories:

        category_stats[category.id] = {

            "products": 0,

            "quantity": 0,

            "cost": 0,

            "profit": 0

        }

    for item in inventory_items:

        product = item.product
        if not product:
            continue

        category_id = product.category_id

        quantity = item.quantity

        cost_total = (
            quantity *
            product.cost_price
        )

        profit_total = (
            quantity *
            (
                product.sell_price
                -
                product.cost_price
            )
        )

        total_items += 1

        total_quantity += quantity

        total_cost += cost_total

        total_profit += profit_total

        if category_id in category_stats:

            category_stats[
                category_id
            ]["products"] += 1

            category_stats[
                category_id
            ]["quantity"] += quantity

            category_stats[
                category_id
            ]["cost"] += cost_total

            category_stats[
                category_id
            ]["profit"] += profit_total

    return render_template(

        "inventory.html",

        inventory_items=
        inventory_items,

        products=
        products,

        categories=
        categories,

        category_stats=
        category_stats,

        total_items=
        total_items,

        total_quantity=
        total_quantity,

        total_cost=
        round(
            total_cost,
            2
        ),

        total_profit=
        round(
            total_profit,
            2
        )

    )

@app.route(
    "/inventory/add",
    methods=["POST"]
)
def add_inventory():

    product_id = int(
        request.form.get("product_id")
    )

    quantity = int(
        request.form.get("quantity")
    )

    inventory = Inventory.query.filter_by(
        product_id=product_id
    ).first()

    if inventory:

        inventory.quantity += quantity

    else:

        inventory = Inventory(
            product_id=product_id,
            quantity=quantity,
            cost_price=0
        )

        db.session.add(inventory)
    product = Product.query.get(
        product_id
    )

    log_action(
        "إضافة مخزون",
        f"{product.name} +{quantity}",
        "INVENTORY"
    )

    db.session.commit()

    return redirect("/inventory")


@app.route("/customers")
@access_required("customers")
def customers():

    customers = active_customers_query().all()

    last_sales = dict(
        db.session.query(
            Sale.customer_id,
            func.max(Sale.created_at)
        )
        .filter(
            Sale.customer_id.isnot(None)
        )
        .group_by(Sale.customer_id)
        .all()
    )

    for customer in customers:
        last_sale = last_sales.get(customer.id)
        customer.last_sale_ts = (
            last_sale.timestamp()
            if last_sale else 0
        )

    return render_template(
        "customers.html",
        customers=customers
    )

@app.route(
    "/customers/add",
    methods=["POST"]
)
def add_customer():

    customer = Customer(
        name=request.form.get("name")
    )

    db.session.add(customer)

    db.session.commit()

    return redirect("/customers")

@app.route("/customer/<int:customer_id>")
@access_required("customers")
def customer_details(customer_id):

    customer = get_active_customer(
        customer_id
    )

    return render_template(
        "customer_details.html",
        customer=customer
    )


@app.route(
    "/customer/<int:customer_id>/delete",
    methods=["POST"]
)
@access_required("customers")
def delete_customer(customer_id):

    customer = get_active_customer(
        customer_id
    )

    name = customer.name
    balance = float(customer.balance or 0)

    customer.is_active = False

    log_action(
        "حذف حساب عميل",
        f"{name} | الرصيد: {balance}",
        "حسابات الدين",
    )

    db.session.commit()

    return redirect("/customers")


@app.route(
    "/customer/<int:customer_id>/add-balance",
    methods=["GET", "POST"]
)
def add_balance(customer_id):

    if "user_id" not in session:
        return redirect(url_for("login"))

    customer = get_active_customer(
        customer_id
    )

    if request.method == "POST":

        amount = float(
            request.form.get("amount")
        )

        customer.balance += amount
        transaction = CustomerTransaction(
            customer_id=customer.id,
            amount=amount,
            transaction_type="deposit",
            description="إضافة رصيد"
        )

        db.session.add(transaction)
        log_action(
            "إضافة رصيد",
            f"{customer.name} +{amount}",
            "حسابات الدين"
        )
        db.session.commit()

        return redirect(
            f"/customer/{customer.id}"
        )

    return render_template(
        "add_balance.html",
        customer=customer
    )


@app.route(
    "/customer/<int:customer_id>/sale"
)
def customer_sale_categories(customer_id):

    if "user_id" not in session:
        return redirect(url_for("login"))

    customer = get_active_customer(
        customer_id
    )

    categories = Category.query.all()

    return render_template(
        "customer_sale_categories.html",
        customer=customer,
        categories=categories
    )

@app.route(
    "/customer/<int:customer_id>/sale/category/<int:category_id>"
)
def customer_sale_products(
    customer_id,
    category_id
):

    customer = get_active_customer(
        customer_id
    )

    category = Category.query.get_or_404(
        category_id
    )

    products = Product.query.filter_by(
        category_id=category_id
    ).all()

    return render_template(
        "customer_sale_products.html",
        customer=customer,
        category=category,
        products=products
    )

@app.route(
    "/customer/<int:customer_id>/buy/<int:product_id>",
    methods=["POST"]
)
def customer_buy_product(
    customer_id,
    product_id
):

    customer = get_active_customer(
        customer_id
    )

    product = Product.query.get_or_404(
        product_id
    )

    inventory = Inventory.query.filter_by(
        product_id=product.id
    ).first()

    if not inventory or inventory.quantity <= 0:
        return """
        <script>
            alert('المنتج غير متوفر بالمخزون');
            window.history.back();
        </script>
        """

    sell_price = float(
        request.form.get(
            "sell_price"
        )
    )

    customer.balance -= sell_price

    inventory.quantity -= 1

    sale = Sale(
        product_id=product.id,
        user_id=session["user_id"],
        customer_id=customer.id,
        sell_price=sell_price,
        cost_price=product.cost_price,
        payment_method="credit",
        voided=False,
    )

    db.session.add(sale)

    transaction = CustomerTransaction(
        customer_id=customer.id,
        amount=-sell_price,
        transaction_type="sale",
        description=f"شراء {product.name}"
    )

    db.session.add(transaction)

    db.session.commit()

    return redirect(
        f"/customer/{customer.id}"
    )




@app.route(
    "/customer/<int:customer_id>/history"
)
def customer_history(customer_id):

    if "user_id" not in session:
        return redirect(url_for("login"))

    customer = Customer.query.get_or_404(
        customer_id
    )

    filter_type = request.args.get(
        "filter",
        "all"
    )

    from_date = request.args.get(
        "from_date"
    )

    to_date = request.args.get(
        "to_date"
    )

    query = CustomerTransaction.query.filter_by(
        customer_id=customer.id
    )

    today = date.today()

    if filter_type == "today":

        query = query.filter(
            db.func.date(
                CustomerTransaction.created_at
            ) == today
        )

    elif filter_type == "week":

        week_start = (
            today -
            timedelta(
                days=today.weekday()
            )
        )

        query = query.filter(
            CustomerTransaction.created_at >=
            datetime.combine(
                week_start,
                datetime.min.time()
            )
        )

    elif filter_type == "month":

        month_start = date(
            today.year,
            today.month,
            1
        )

        query = query.filter(
            CustomerTransaction.created_at >=
            datetime.combine(
                month_start,
                datetime.min.time()
            )
        )

    if from_date:

        query = query.filter(
            CustomerTransaction.created_at >=
            datetime.strptime(
                from_date,
                "%Y-%m-%d"
            )
        )

    if to_date:

        query = query.filter(
            CustomerTransaction.created_at <
            datetime.strptime(
                to_date,
                "%Y-%m-%d"
            ) + timedelta(days=1)
        )

    transactions = query.order_by(
        CustomerTransaction.created_at.desc()
    ).all()

    deposits_total = 0

    purchases_total = 0

    for transaction in transactions:

        if transaction.amount > 0:

            deposits_total += (
                transaction.amount
            )

        elif transaction.amount < 0:

            purchases_total += abs(
                transaction.amount
            )

    running_balance = customer.balance

    for transaction in transactions:

        transaction.balance_after = (
            running_balance
        )

        running_balance -= (
            transaction.amount
        )

    last_date = None

    for transaction in transactions:
        current_date = (
            transaction.created_at
                .strftime("%Y-%m-%d")
        )

        transaction.show_date = (
                current_date != last_date
        )

        last_date = current_date

    return render_template(
        "customer_history.html",

        customer=customer,

        transactions=transactions,

        deposits_total=round(
            deposits_total,
            2
        ),

        purchases_total=round(
            purchases_total,
            2
        ),

        net_change=round(
            deposits_total -
            purchases_total,
            2
        ),

        filter_type=filter_type,

        from_date=from_date or "",

        to_date=to_date or ""
    )

@app.route("/statistics")
@access_required("statistics")
def statistics():

    today = date.today()

    timeframe = request.args.get(
        "timeframe",
        "month"
    )

    custom_from = request.args.get(
        "from_date"
    )

    custom_to = request.args.get(
        "to_date"
    )

    today = date.today()

    if timeframe == "today":

        start_date = today

        end_date = today

    elif timeframe == "yesterday":

        start_date = (
                today -
                timedelta(days=1)
        )

        end_date = start_date

    elif timeframe == "7days":

        start_date = (
                today -
                timedelta(days=6)
        )

        end_date = today

    elif timeframe == "30days":

        start_date = (
                today -
                timedelta(days=29)
        )

        end_date = today

    elif timeframe == "year":

        start_date = date(
            today.year,
            1,
            1
        )

        end_date = today

    elif (
            timeframe == "custom"
            and
            custom_from
            and
            custom_to
    ):

        start_date = datetime.strptime(
            custom_from,
            "%Y-%m-%d"
        ).date()

        end_date = datetime.strptime(
            custom_to,
            "%Y-%m-%d"
        ).date()

    else:

        start_date = date(
            today.year,
            today.month,
            1
        )

        end_date = today

    sales = [

        sale

        for sale in

        active_sales_query().all()

        if

        start_date

        <=

        sale.created_at.date()

        <=

        end_date

    ]

    expenses = [

        expense

        for expense in

        Expense.query.all()

        if

        Expense.effective_date(expense)

        is not None

        and

        start_date

        <=

        Expense.effective_date(expense)

        <=

        end_date

    ]

    customers = active_customers_query().all()

    products = Product.query.all()

    damaged_items = [

        item

        for item in

        DamagedItem.query.all()

        if

        DamagedItem.effective_date(item)

        is not None

        and

        start_date

        <=

        DamagedItem.effective_date(item)

        <=

        end_date

    ]

    users = User.query.all()

    inventory_items = Inventory.query.all()

    from collections import Counter

    hour_counter = Counter()

    sales_today_count = 0
    sales_month_count = 0
    sales_year_count = 0

    for sale in sales:

        hour_counter[
            sale.created_at.hour
        ] += 1

        if sale.created_at.date() == today:
            sales_today_count += 1

        if (
                sale.created_at.month
                ==
                today.month

                and

                sale.created_at.year
                ==
                today.year
        ):
            sales_month_count += 1

        if sale.created_at.year == today.year:
            sales_year_count += 1

    busiest_hour = "لا يوجد"
    slowest_hour = "لا يوجد"

    if hour_counter:
        busiest_hour_num = max(
            hour_counter,
            key=hour_counter.get
        )

        slowest_hour_num = min(
            hour_counter,
            key=hour_counter.get
        )

        def format_hour_range(hour):
            next_hour = (
                                hour + 1
                        ) % 24

            start = datetime.strptime(
                str(hour),
                "%H"
            ).strftime(
                "%I:00 %p"
            )

            end = datetime.strptime(
                str(next_hour),
                "%H"
            ).strftime(
                "%I:00 %p"
            )

            start = (
                start
                    .replace("AM", "ص")
                    .replace("PM", "م")
            )

            end = (
                end
                    .replace("AM", "ص")
                    .replace("PM", "م")
            )

            return f"{start} - {end}"

        busiest_hour = format_hour_range(
            busiest_hour_num
        )

        slowest_hour = format_hour_range(
            slowest_hour_num
        )

    # =====================
    # MONEY
    # =====================

    today_revenue = 0
    today_profit = 0

    month_revenue = 0
    month_profit = 0

    year_revenue = 0
    year_profit = 0

    biggest_sale = 0

    daily_revenue = {}

    total_revenue = 0
    total_profit = 0

    for sale in sales:

        product = sale.product

        profit = sale_gross_profit(sale)

        total_revenue += sale.sell_price
        total_profit += profit

        sale_date = sale.created_at.date()

        if sale.sell_price > biggest_sale:
            biggest_sale = sale.sell_price

        if sale_date == today:

            today_revenue += sale.sell_price
            today_profit += profit

        if (
            sale.created_at.month
            ==
            today.month

            and

            sale.created_at.year
            ==
            today.year
        ):

            month_revenue += sale.sell_price
            month_profit += profit

        if sale.created_at.year == today.year:

            year_revenue += sale.sell_price
            year_profit += profit

        key = sale_date.strftime(
            "%Y-%m-%d"
        )

        daily_revenue[key] = (
            daily_revenue.get(
                key,
                0
            )
            +
            sale.sell_price
        )

    average_sale = round(
        total_revenue / len(sales),
        2
    ) if sales else 0

    average_daily_revenue = round(
        total_revenue /
        max(
            1,
            len(daily_revenue)
        ),
        2
    )

    best_day = "لا يوجد"
    best_day_value = 0

    worst_day = "لا يوجد"
    worst_day_value = 0

    if daily_revenue:

        best_day = max(
            daily_revenue,
            key=daily_revenue.get
        )

        best_day_value = daily_revenue[
            best_day
        ]

        worst_day = min(
            daily_revenue,
            key=daily_revenue.get
        )

        worst_day_value = daily_revenue[
            worst_day
        ]

    # =====================
    # CATEGORY INTELLIGENCE
    # =====================

    category_sales = {}

    category_revenue = {}

    category_profit = {}

    for sale in sales:
        if not sale.product or not sale.product.category:
            continue

        category_name = sale.product.category.name

        profit = sale_gross_profit(sale)

        category_sales[
            category_name
        ] = (
                category_sales.get(
                    category_name,
                    0
                )
                + 1
        )

        category_revenue[
            category_name
        ] = (
                category_revenue.get(
                    category_name,
                    0
                )
                + sale.sell_price
        )

        category_profit[
            category_name
        ] = (
                category_profit.get(
                    category_name,
                    0
                )
                + profit
        )

    best_category_sales = (
        max(
            category_sales,
            key=category_sales.get
        )
        if category_sales
        else "لا يوجد"
    )

    best_category_revenue = (
        max(
            category_revenue,
            key=category_revenue.get
        )
        if category_revenue
        else "لا يوجد"
    )

    best_category_profit_name = (
        max(
            category_profit,
            key=category_profit.get
        )
        if category_profit
        else "لا يوجد"
    )

    best_category_profit_amount = (
        category_profit.get(
            best_category_profit_name,
            0
        )
        if category_profit
        else 0
    )

    best_category_profit = (
        best_category_profit_name
    )

    worst_category_sales = (
        min(
            category_sales,
            key=category_sales.get
        )
        if category_sales
        else "لا يوجد"
    )

    worst_category_revenue = (
        min(
            category_revenue,
            key=category_revenue.get
        )
        if category_revenue
        else "لا يوجد"
    )

    worst_category_profit = (
        min(
            category_profit,
            key=category_profit.get
        )
        if category_profit
        else "لا يوجد"
    )
    # =====================
    # CUSTOMER INTELLIGENCE
    # =====================

    customer_purchase_count = {}

    customer_purchase_value = {}

    for sale in sales:

        if not sale.customer:
            continue

        name = sale.customer.name

        customer_purchase_count[name] = (
                customer_purchase_count.get(
                    name,
                    0
                ) + 1
        )

        customer_purchase_value[name] = (
                customer_purchase_value.get(
                    name,
                    0
                ) + sale.sell_price
        )

    most_active_customer = "لا يوجد"

    highest_spending_customer = "لا يوجد"

    if customer_purchase_count:
        most_active_customer = max(
            customer_purchase_count,
            key=customer_purchase_count.get
        )

    if customer_purchase_value:
        highest_spending_customer = max(
            customer_purchase_value,
            key=customer_purchase_value.get
        )

    # =====================
    # INVENTORY INTELLIGENCE
    # =====================

    inventory_value = 0

    inventory_expected_revenue = 0

    inventory_expected_profit = 0

    out_of_stock_products = []

    low_stock_products = []

    for item in inventory_items:

        if not item.product:
            continue

        cost_total = (
                item.quantity
                * item.product.cost_price
        )

        revenue_total = (
                item.quantity
                * item.product.sell_price
        )

        inventory_value += cost_total

        inventory_expected_revenue += revenue_total

        inventory_expected_profit += (
                revenue_total
                - cost_total
        )

        if item.quantity <= 0:

            out_of_stock_products.append({
                "name": item.product.name,
                "qty": item.quantity
            })

        elif item.quantity <= 5:

            low_stock_products.append({
                "name": item.product.name,
                "qty": item.quantity
            })

    # =====================
    # PRODUCT INTELLIGENCE
    # =====================

    products_sold_once = []

    product_sales_counter = {}

    for sale in sales:
        if not sale.product:
            continue

        name = sale.product.name

        product_sales_counter[name] = (
                product_sales_counter.get(
                    name,
                    0
                ) + 1
        )

    for name, count in product_sales_counter.items():

        if count == 1:
            products_sold_once.append(
                name
            )

    highest_margin_products = []

    lowest_margin_products = []

    margin_data = []

    for product in products:

        if product.sell_price <= 0:
            continue

        margin = (
                         (
                                 product.sell_price
                                 -
                                 product.cost_price
                         )
                         /
                         product.sell_price
                 ) * 100

        margin_data.append(
            (
                product.name,
                round(margin, 2)
            )
        )

    highest_margin_products = sorted(
        margin_data,
        key=lambda x: x[1],
        reverse=True
    )[:10]

    lowest_margin_products = sorted(
        margin_data,
        key=lambda x: x[1]
    )[:10]

    # =====================
    # TIME INTELLIGENCE
    # =====================

    sales_by_hour = {
        h: 0
        for h in range(24)
    }

    revenue_by_hour = {
        h: 0
        for h in range(24)
    }

    profit_by_hour = {
        h: 0
        for h in range(24)
    }

    weekday_names = [
        "الاثنين",
        "الثلاثاء",
        "الأربعاء",
        "الخميس",
        "الجمعة",
        "السبت",
        "الأحد"
    ]

    sales_by_weekday = {
        day: 0
        for day in weekday_names
    }

    revenue_by_weekday = {
        day: 0
        for day in weekday_names
    }

    profit_by_weekday = {
        day: 0
        for day in weekday_names
    }

    for sale in sales:
        hour = sale.created_at.hour

        weekday = weekday_names[
            sale.created_at.weekday()
        ]

        profit = sale_gross_profit(sale)

        sales_by_hour[hour] += 1

        revenue_by_hour[hour] += (
            sale.sell_price
        )

        profit_by_hour[hour] += (
            profit
        )

        sales_by_weekday[
            weekday
        ] += 1

        revenue_by_weekday[
            weekday
        ] += sale.sell_price

        profit_by_weekday[
            weekday
        ] += profit
    # =====================
    # FORECASTING
    # =====================

    days_in_period = max(
        1,
        (end_date - start_date).days + 1
    )

    period_expenses = sum(
        float(expense.amount or 0)
        for expense in expenses
    )

    damaged_loss = sum(
        float(item.quantity or 0) *
        float(item.cost_price or 0)
        for item in damaged_items
    )

    period_net_profit = (
        total_profit
        - period_expenses
        - damaged_loss
    )

    forecast_window_days = min(7, days_in_period)
    recent_start = end_date - timedelta(
        days=forecast_window_days - 1
    )
    if recent_start < start_date:
        recent_start = start_date

    recent_days_count = max(
        1,
        (end_date - recent_start).days + 1,
    )

    daily_revenue = {}
    daily_cogs = {}
    daily_period_expenses = {}
    daily_period_damaged = {}

    for day_offset in range(days_in_period):
        day = start_date + timedelta(days=day_offset)
        daily_revenue[day] = 0.0
        daily_cogs[day] = 0.0
        daily_period_expenses[day] = 0.0
        daily_period_damaged[day] = 0.0

    for sale in sales:
        day = sale.created_at.date()
        if day in daily_revenue:
            daily_revenue[day] += float(
                sale.sell_price or 0
            )
            daily_cogs[day] += sale_unit_cost(sale)

    for expense in expenses:
        day = Expense.effective_date(expense)
        if day and day in daily_period_expenses:
            daily_period_expenses[day] += float(
                expense.amount or 0
            )

    for item in damaged_items:
        day = DamagedItem.effective_date(item)
        if day and day in daily_period_damaged:
            daily_period_damaged[day] += (
                float(item.quantity or 0)
                * float(item.cost_price or 0)
            )

    recent_revenue = sum(
        daily_revenue[day]
        for day in daily_revenue
        if recent_start <= day <= end_date
    )

    recent_cogs = sum(
        daily_cogs[day]
        for day in daily_cogs
        if recent_start <= day <= end_date
    )

    recent_expenses = sum(
        daily_period_expenses[day]
        + daily_period_damaged[day]
        for day in daily_revenue
        if recent_start <= day <= end_date
    )

    daily_avg_income = (
        recent_revenue / recent_days_count
    )

    daily_avg_cogs = (
        recent_cogs / recent_days_count
    )

    daily_avg_expenses = (
        recent_expenses / recent_days_count
    )

    (
        forecast_tomorrow_income,
        forecast_tomorrow_cogs,
        forecast_tomorrow_expenses,
        forecast_tomorrow_profit,
    ) = build_forecast_totals(
        daily_avg_income,
        daily_avg_cogs,
        daily_avg_expenses,
        1,
    )

    (
        forecast_7day_income,
        forecast_7day_cogs,
        forecast_7day_expenses,
        forecast_7day_profit,
    ) = build_forecast_totals(
        daily_avg_income,
        daily_avg_cogs,
        daily_avg_expenses,
        7,
    )

    (
        forecast_30day_income,
        forecast_30day_cogs,
        forecast_30day_expenses,
        forecast_30day_profit,
    ) = build_forecast_totals(
        daily_avg_income,
        daily_avg_cogs,
        daily_avg_expenses,
        30,
    )

    if today.month == 12:
        next_month_year = today.year + 1
        next_month = 1
    else:
        next_month_year = today.year
        next_month = today.month + 1

    days_in_next_month = monthrange(
        next_month_year,
        next_month
    )[1]

    (
        forecast_next_month_income,
        forecast_next_month_cogs,
        forecast_next_month_expenses,
        forecast_next_month_profit,
    ) = build_forecast_totals(
        daily_avg_income,
        daily_avg_cogs,
        daily_avg_expenses,
        days_in_next_month,
    )

    # =====================
    # CREDIT
    # =====================

    total_customer_debt = 0

    debtors = []

    for customer in customers:

        if customer.balance < 0:

            debt = abs(
                customer.balance
            )

            total_customer_debt += debt

            debtors.append(
                (
                    customer.name,
                    debt
                )
            )

    debtors.sort(
        key=lambda x: x[1],
        reverse=True
    )

    # =====================
    # BUSINESS VALUE
    # =====================

    customer_credit_balances = sum(
        customer.balance
        for customer in customers
        if customer.balance > 0
    )

    current_assets = (
        inventory_value
        + total_customer_debt
    )

    current_liabilities = customer_credit_balances

    net_position = (
        current_assets - current_liabilities
    )

    average_monthly_profit = (
            year_profit
            /
            max(
                1,
                today.month
            )
    )

    business_value_conservative = round(
        net_position
        +
        (
                average_monthly_profit
                * 3
        ),
        2
    )

    business_value_realistic = round(
        net_position
        +
        (
                average_monthly_profit
                * 6
        ),
        2
    )

    business_value_optimistic = round(
        net_position
        +
        (
                average_monthly_profit
                * 12
        ),
        2
    )
    product_last_sale = {}

    for sale in sales:
        if not sale.product:
            continue

        product_last_sale[
            sale.product.name
        ] = sale.created_at

    dead_products = []

    for product in products:

        if product.name not in product_last_sale:
            dead_products.append(
                product.name
            )

            continue

        days = (

                today
                -
                product_last_sale[
                    product.name
                ].date()

        ).days

        if days >= 30:
            dead_products.append(
                product.name
            )

    # =====================
    # ACTION CENTER
    # =====================

    action_items = []

    for item in out_of_stock_products[:10]:
        action_items.append(
            f"اطلب مخزوناً فورياً للمنتج: {item}"
        )

    for item in low_stock_products[:10]:
        action_items.append(
            f"المخزون منخفض للمنتج: {item}"
        )

    for item in dead_products[:10]:
        action_items.append(
            f"راجع أو أوقف المنتج: {item}"
        )

    for debtor in debtors[:10]:
        action_items.append(
            f"تحصيل دين من: {debtor[0]}"
        )

    action_items = action_items[:20]

    # =====================
    # EXPLANATIONS
    # =====================

    stat_explanations = {

        "revenue":
            {
                "title": "الإيراد",
                "description": "إجمالي قيمة المبيعات",
                "formula": "مجموع أسعار البيع",
                "importance": "يقيس حجم النشاط"
            },

        "profit":
            {
                "title": "مجمل الربح",
                "description": "الربح بعد تكلفة البضاعة المباعة",
                "formula": "البيع - التكلفة",
                "importance": "يقيس أداء المنتجات"
            },

        "expenses":
            {
                "title": "المصروفات",
                "description": "إجمالي المصروفات",
                "formula": "مجموع المصروفات",
                "importance": "متابعة التكاليف"
            },

        "net_profit":
            {
                "title": "صافي الربح",
                "description": "الربح بعد المصروفات والتالف",
                "formula": "مجمل الربح - المصروفات - التالف",
                "importance": "قياس نجاح المشروع"
            },

        "debt":
            {
                "title": "ديون العملاء",
                "description": "المبالغ المستحقة",
                "formula": "إجمالي الأرصدة السالبة",
                "importance": "إدارة السيولة"
            },

        "inventory":
            {
                "title": "قيمة المخزون",
                "description": "تكلفة البضاعة الحالية",
                "formula": "الكمية × التكلفة",
                "importance": "قياس رأس المال"
            }

    }
    # =====================
    # PRODUCTS
    # =====================

    product_sales = {}
    product_revenue = {}
    product_profit = {}

    for sale in sales:

        name = sale_product_name(sale)

        profit = sale_gross_profit(sale)

        product_sales[name] = (
            product_sales.get(
                name,
                0
            )
            + 1
        )

        product_revenue[name] = (
            product_revenue.get(
                name,
                0
            )
            + sale.sell_price
        )

        product_profit[name] = (
            product_profit.get(
                name,
                0
            )
            + profit
        )

    total_product_sales = sum(
        product_sales.values()
    )

    product_intelligence = []

    for product in products:

        sales_count = product_sales.get(
            product.name,
            0
        )

        revenue = round(
            product_revenue.get(
                product.name,
                0
            ),
            2
        )

        profit = round(
            product_profit.get(
                product.name,
                0
            ),
            2
        )

        margin = 0

        if revenue > 0:
            margin = round(
                (
                        profit
                        /
                        revenue
                ) * 100,
                2
            )

        contribution = 0

        if total_revenue > 0:
            contribution = round(
                (
                        revenue
                        /
                        total_revenue
                ) * 100,
                2
            )

        product_intelligence.append({

            "name":
                product.name,

            "sales":
                sales_count,

            "revenue":
                revenue,

            "profit":
                profit,

            "margin":
                margin,

            "contribution":
                contribution

        })

    product_intelligence = sorted(

        product_intelligence,

        key=lambda x: x["sales"],

        reverse=True

    )

    product_limit = int(
        request.args.get(
            "product_limit",
            25
        )
    )

    product_intelligence = (
        product_intelligence[:product_limit]
    )

    top_products = sorted(
        product_sales.items(),
        key=lambda x: x[1],
        reverse=True
    )[:10]

    worst_products = sorted(
        product_sales.items(),
        key=lambda x: x[1]
    )[:10]

    top_profit_products = sorted(
        product_profit.items(),
        key=lambda x: x[1],
        reverse=True
    )[:10]

    top_revenue_products = sorted(
        product_revenue.items(),
        key=lambda x: x[1],
        reverse=True
    )[:10]



    # =====================
    # EXPENSES
    # =====================

    today_expenses = 0

    month_expenses = 0

    year_expenses = 0

    biggest_expense = 0

    for expense in expenses:

        effective = Expense.effective_date(
            expense
        )

        if not effective:
            continue

        if expense.amount > biggest_expense:
            biggest_expense = expense.amount

        if effective == today:
            today_expenses += expense.amount

        if (
            effective.month
            ==
            today.month

            and

            effective.year
            ==
            today.year
        ):
            month_expenses += expense.amount

        if effective.year == today.year:
            year_expenses += expense.amount

    expense_ratio = 0

    if total_revenue > 0:

        expense_ratio = round(

            (
                sum(
                    float(e.amount or 0)
                    for e in expenses
                )
                /
                total_revenue
            )
            *
            100,

            2

        )

    # =====================
    # DAMAGED
    # =====================

    damaged_products = {}

    for item in damaged_items:
        if not item.product:
            continue
        damaged_products[
            item.product.name
        ] = (

            damaged_products.get(
                item.product.name,
                0
            )

            +

            item.quantity

        )

    most_damaged = "لا يوجد"

    if damaged_products:

        most_damaged = max(
            damaged_products,
            key=damaged_products.get
        )

    period_net_profit = (
        total_profit
        - period_expenses
        - damaged_loss
    )

    largest_debt = 0

    largest_debt_name = "لا يوجد"

    if debtors:
        largest_debt_name = debtors[0][0]
        largest_debt = debtors[0][1]

    largest_payment = 0

    largest_payment_name = "لا يوجد"

    for transaction in CustomerTransaction.query.all():

        if (

                transaction.amount > 0

                and

                transaction.amount > largest_payment

        ):
            largest_payment = (
                transaction.amount
            )

            largest_payment_name = (
                transaction.customer.name
            )
    # =====================
    # EMPLOYEES
    # =====================

    employee_sales = {}

    employee_revenue = {}

    employee_profit = {}

    for sale in sales:

        username = (
            sale.user.username
        )

        profit = sale_gross_profit(sale)

        employee_sales[
            username
        ] = (
            employee_sales.get(
                username,
                0
            )
            + 1
        )

        employee_revenue[
            username
        ] = (
            employee_revenue.get(
                username,
                0
            )
            + sale.sell_price
        )

        employee_profit[
            username
        ] = (
            employee_profit.get(
                username,
                0
            )
            + profit
        )

    top_employee = "لا يوجد"
    top_employee_sales = 0

    worst_employee = "لا يوجد"
    worst_employee_sales = 0
    daily_revenue = {}

    daily_profit = {}

    daily_sales = {}

    daily_expenses = {}

    monthly_revenue = {}

    monthly_profit = {}

    monthly_sales = {}

    top_hours = sorted(

        sales_by_hour.items(),

        key=lambda x: x[1],

        reverse=True

    )[:5]

    top_weekdays = sorted(

        sales_by_weekday.items(),

        key=lambda x: x[1],

        reverse=True

    )

    selected_timeframe = timeframe
    if employee_sales:
        top_employee = max(
            employee_sales,
            key=employee_sales.get
        )

        top_employee_sales = (
            employee_sales[
                top_employee
            ]
        )

        worst_employee = min(
            employee_sales,
            key=employee_sales.get
        )

        worst_employee_sales = (
            employee_sales[
                worst_employee
            ]
        )
        # =====================
        # DAILY TRENDS (30 DAYS)
        # =====================



        daily_revenue = {}

        daily_profit = {}

        daily_sales = {}

        daily_expenses = {}

        for i in range(29, -1, -1):
            day = today - timedelta(days=i)

            key = day.strftime(
                "%m-%d"
            )

            daily_revenue[key] = 0

            daily_profit[key] = 0

            daily_sales[key] = 0

            daily_expenses[key] = 0

        for sale in sales:

            sale_day = sale.created_at.date()

            if (
                    today - sale_day
            ).days > 29:
                continue

            key = sale_day.strftime(
                "%m-%d"
            )

            profit = sale_gross_profit(sale)

            daily_revenue[key] += (
                sale.sell_price
            )

            daily_profit[key] += (
                profit
            )

            daily_sales[key] += 1

        for expense in expenses:

            effective = Expense.effective_date(
                expense
            )

            if not effective:
                continue

            expense_day = effective

            if (
                    today - expense_day
            ).days > 29:
                continue

            key = expense_day.strftime(
                "%m-%d"
            )

            daily_expenses[key] += (
                expense.amount
            )

        # =====================
        # MONTHLY TRENDS
        # =====================

        monthly_revenue = {}

        monthly_profit = {}

        monthly_sales = {}

        for sale in sales:
            month_key = (
                sale.created_at.strftime(
                    "%Y-%m"
                )
            )

            profit = sale_gross_profit(sale)

            monthly_revenue[
                month_key
            ] = (
                    monthly_revenue.get(
                        month_key,
                        0
                    )
                    + sale.sell_price
            )

            monthly_profit[
                month_key
            ] = (
                    monthly_profit.get(
                        month_key,
                        0
                    )
                    + profit
            )

            monthly_sales[
                month_key
            ] = (
                    monthly_sales.get(
                        month_key,
                        0
                    )
                    + 1
            )

    return render_template(


        "statistics.html",

        today_revenue=round(
            today_revenue,
            2
        ),

        today_profit=round(
            today_profit,
            2
        ),

        month_revenue=round(
            month_revenue,
            2
        ),

        month_profit=round(
            month_profit,
            2
        ),

        period_revenue=round(
            total_revenue,
            2
        ),

        period_profit=round(
            total_profit,
            2
        ),

        period_net_profit=round(
            period_net_profit,
            2
        ),

        period_expenses=round(
            period_expenses,
            2
        ),

        year_revenue=round(
            year_revenue,
            2
        ),

        year_profit=round(
            year_profit,
            2
        ),

        average_sale=
        average_sale,

        average_daily_revenue=
        average_daily_revenue,

        biggest_sale=
        biggest_sale,

        best_day=
        best_day,

        best_day_value=
        round(
            best_day_value,
            2
        ),

        worst_day=
        worst_day,

        worst_day_value=
        round(
            worst_day_value,
            2
        ),

        top_products=
        top_products,

        product_intelligence=
        product_intelligence,

        product_limit=
        product_limit,

        worst_products=
        worst_products,

        top_profit_products=
        top_profit_products,

        top_revenue_products=
        top_revenue_products,

        total_customer_debt=
        round(
            total_customer_debt,
            2
        ),

        debtors=
        debtors[:10],

        today_expenses=
        round(
            today_expenses,
            2
        ),

        month_expenses=
        round(
            month_expenses,
            2
        ),

        year_expenses=
        round(
            year_expenses,
            2
        ),

        biggest_expense=
        round(
            biggest_expense,
            2
        ),

        expense_ratio=
        expense_ratio,

        damaged_loss=
        round(
            damaged_loss,
            2
        ),

        most_damaged=
        most_damaged,

        employee_sales=
        employee_sales,

        employee_revenue=
        employee_revenue,

        employee_profit=
        employee_profit,

        customer_purchase_count=
        customer_purchase_count,

        customer_purchase_value=
        customer_purchase_value,

        most_active_customer=
        most_active_customer,

        highest_spending_customer=
        highest_spending_customer,

        inventory_value=
        round(
            inventory_value,
            2
        ),

        inventory_expected_revenue=
        round(
            inventory_expected_revenue,
            2
        ),

        inventory_expected_profit=
        round(
            inventory_expected_profit,
            2
        ),

        out_of_stock_products=
        out_of_stock_products,

        low_stock_products=
        low_stock_products,

        products_sold_once=
        products_sold_once,

        highest_margin_products=
        highest_margin_products,

        lowest_margin_products=
        lowest_margin_products,

        category_sales=
        category_sales,

        category_revenue=
        category_revenue,

        category_profit=
        category_profit,

        best_category_sales=
        best_category_sales,

        best_category_revenue=
        best_category_revenue,

        best_category_profit=
        best_category_profit,

        best_category_profit_name=
        best_category_profit_name,

        best_category_profit_amount=round(
            best_category_profit_amount,
            2
        ),

        worst_category_sales=
        worst_category_sales,

        worst_category_revenue=
        worst_category_revenue,

        worst_category_profit=
        worst_category_profit,

        sales_by_hour=
        sales_by_hour,

        revenue_by_hour=
        revenue_by_hour,

        profit_by_hour=
        profit_by_hour,

        sales_by_weekday=
        sales_by_weekday,

        revenue_by_weekday=
        revenue_by_weekday,

        profit_by_weekday=
        profit_by_weekday,

        daily_revenue=
        daily_revenue,

        daily_profit=
        daily_profit,

        daily_sales=
        daily_sales,

        daily_expenses=
        daily_expenses,

        monthly_revenue=
        monthly_revenue,

        monthly_profit=
        monthly_profit,

        monthly_sales=
        monthly_sales,

        sales_today_count=
        sales_today_count,

        sales_month_count=
        sales_month_count,

        sales_year_count=
        sales_year_count,

        busiest_hour=
        busiest_hour,

        slowest_hour=
        slowest_hour,

        dead_products=
        dead_products,

        largest_debt=
        largest_debt,

        largest_debt_name=
        largest_debt_name,

        largest_payment=
        largest_payment,

        largest_payment_name=
        largest_payment_name,

        top_employee=
        top_employee,

        top_employee_sales=
        top_employee_sales,

        worst_employee=
        worst_employee,

        worst_employee_sales=
        worst_employee_sales,

        selected_timeframe=
        selected_timeframe,

        custom_from=
        custom_from,

        custom_to=
        custom_to,

        daily_avg_income=
        round(daily_avg_income, 2),

        daily_avg_cogs=
        round(daily_avg_cogs, 2),

        daily_avg_expenses=
        round(daily_avg_expenses, 2),

        days_in_next_month=
        days_in_next_month,

        forecast_tomorrow_income=
        forecast_tomorrow_income,

        forecast_tomorrow_cogs=
        forecast_tomorrow_cogs,

        forecast_tomorrow_expenses=
        forecast_tomorrow_expenses,

        forecast_7day_income=
        forecast_7day_income,

        forecast_7day_cogs=
        forecast_7day_cogs,

        forecast_7day_expenses=
        forecast_7day_expenses,

        forecast_30day_income=
        forecast_30day_income,

        forecast_30day_cogs=
        forecast_30day_cogs,

        forecast_30day_expenses=
        forecast_30day_expenses,

        forecast_next_month_income=
        forecast_next_month_income,

        forecast_next_month_cogs=
        forecast_next_month_cogs,

        forecast_next_month_expenses=
        forecast_next_month_expenses,

        forecast_next_month_profit=
        forecast_next_month_profit,

        forecast_tomorrow_profit=
        forecast_tomorrow_profit,

        forecast_7day_profit=
        forecast_7day_profit,

        forecast_30day_profit=
        forecast_30day_profit,

        business_value_conservative=
        business_value_conservative,

        business_value_realistic=
        business_value_realistic,

        business_value_optimistic=
        business_value_optimistic,

        action_items=
        action_items,

        stat_explanations=
        stat_explanations,

        top_hours=
        top_hours,

        top_weekdays=
        top_weekdays,

    )

@app.route("/accounting")
@access_required("accounting")
def accounting():
    period = request.args.get("period")
    from_date = request.args.get("from_date")
    to_date = request.args.get("to_date")

    period, from_date, to_date = resolve_report_period(
        period,
        from_date,
        to_date,
    )

    period_labels = {
        "today": "اليوم",
        "week": "آخر 7 أيام",
        "month": "هذا الشهر",
        "30days": "آخر 30 يوم",
        "year": "هذه السنة",
        "custom": "فترة مخصصة",
    }
    period_label = period_labels.get(period, "هذا الشهر")

    today = date.today()
    alerts = []

    sales_query = apply_sale_date_range(
        active_sales_query(),
        from_date,
        to_date,
    )
    sales = (
        sales_query
        .options(joinedload(Sale.product))
        .all()
    )

    sale_totals = compute_sale_totals(sales)
    total_sales = sale_totals["total_sales"]
    total_cogs = sale_totals["total_cogs"]
    total_profit = sale_totals["total_profit"]
    cash_sales = sale_totals["cash_sales"]
    credit_sales = sale_totals["credit_sales"]

    today_sales = 0.0
    today_profit = 0.0
    best_product = {}

    for sale in sales:
        if sale.created_at.date() == today:
            today_sales += float(sale.sell_price or 0)
            today_profit += sale_gross_profit(sale)

        if sale.product:
            product_name = sale.product.name
            best_product[product_name] = (
                best_product.get(product_name, 0) + 1
            )

    top_product = "لا يوجد"
    if best_product:
        top_product = max(
            best_product,
            key=best_product.get,
        )

    inventory_data = compute_inventory_value()
    inventory_value = inventory_data["inventory_value"]
    inventory_items = inventory_data["inventory_items"]
    out_of_stock_count = inventory_data["out_of_stock_count"]
    low_stock_count = inventory_data["low_stock_count"]
    low_stock = inventory_data["low_stock"]

    if out_of_stock_count > 0:
        alerts.append(
            f"نفد مخزون {out_of_stock_count} منتج"
        )

    if low_stock_count > 0:
        alerts.append(
            f"يوجد {low_stock_count} منتج منخفض المخزون"
        )

    if total_sales > 0 and total_cogs == 0:
        alerts.append(
            "تكلفة المنتجات غير مُدخلة — راجع صفحة المنتجات لإظهار مجمل الربح بدقة"
        )

    total_expenses = 0.0
    expenses_query = Expense.query
    expense_date_col = Expense.effective_date_column()

    if from_date:
        expenses_query = expenses_query.filter(
            expense_date_col
            >= datetime.strptime(
                from_date,
                "%Y-%m-%d",
            ).date()
        )

    if to_date:
        expenses_query = expenses_query.filter(
            expense_date_col
            <= datetime.strptime(
                to_date,
                "%Y-%m-%d",
            ).date()
        )

    for expense in expenses_query.all():
        total_expenses += float(expense.amount or 0)

    damaged_loss = 0.0
    damaged_count = 0
    most_damaged_name = "لا يوجد"
    most_damaged_qty = 0

    damaged_query = DamagedItem.query
    damaged_date_col = DamagedItem.effective_date_column()

    if from_date:
        damaged_query = damaged_query.filter(
            damaged_date_col
            >= datetime.strptime(
                from_date,
                "%Y-%m-%d",
            ).date()
        )

    if to_date:
        damaged_query = damaged_query.filter(
            damaged_date_col
            <= datetime.strptime(
                to_date,
                "%Y-%m-%d",
            ).date()
        )

    for item in damaged_query.all():
        damaged_count += 1
        damaged_loss += (
            float(item.quantity or 0)
            * float(item.cost_price or 0)
        )

        if item.quantity > most_damaged_qty:
            most_damaged_qty = item.quantity
            if item.product:
                most_damaged_name = item.product.name

    if damaged_loss > 0:
        alerts.append(
            f"خسائر التالف {round(damaged_loss, 2)} د.أ"
        )

    customer_data = compute_customer_balances()
    total_customer_debt = customer_data["total_customer_debt"]
    customer_credit_balances = customer_data[
        "customer_credit_balances"
    ]
    debtors_count = customer_data["debtors_count"]
    prepaid_count = customer_data["prepaid_count"]
    top_debtor = customer_data["top_debtor"]

    if total_customer_debt > 0:
        alerts.append(
            f"ديون العملاء {round(total_customer_debt, 2)} د.أ"
        )

    net_profit = (
        total_profit
        - total_expenses
        - damaged_loss
    )

    break_even_data = compute_break_even(
        total_sales,
        total_profit,
        total_expenses,
        damaged_loss,
    )

    total_assets = (
        inventory_value + total_customer_debt
    )
    total_liabilities = customer_credit_balances
    net_position = total_assets - total_liabilities

    recent_sales = (
        active_sales_query()
        .order_by(Sale.created_at.desc())
        .limit(100)
        .all()
    )

    return render_template(
        "accounting.html",
        period=period,
        period_label=period_label,
        alerts=alerts,
        damaged_loss=round(damaged_loss, 2),
        break_even_progress=break_even_data[
            "break_even_progress"
        ],
        break_even_sales=round(
            break_even_data["break_even_sales"],
            2,
        ),
        break_even_available=break_even_data[
            "break_even_available"
        ],
        fixed_costs=round(
            break_even_data["fixed_costs"],
            2,
        ),
        gross_margin=round(
            break_even_data["gross_margin"] * 100,
            2,
        ),
        net_margin=round(
            break_even_data["net_margin"] * 100,
            2,
        ),
        total_customer_debt=round(total_customer_debt, 2),
        customer_credit_balances=round(
            customer_credit_balances,
            2,
        ),
        prepaid_count=prepaid_count,
        debtors_count=debtors_count,
        top_debtor=top_debtor,
        out_of_stock_count=out_of_stock_count,
        low_stock_count=low_stock_count,
        damaged_count=damaged_count,
        most_damaged_name=most_damaged_name,
        total_assets=round(total_assets, 2),
        total_liabilities=round(total_liabilities, 2),
        net_position=round(net_position, 2),
        cogs=round(total_cogs, 2),
        from_date=from_date or "",
        to_date=to_date or "",
        recent_sales=recent_sales,
        today_sales=round(today_sales, 2),
        total_sales=round(total_sales, 2),
        today_profit=round(today_profit, 2),
        total_profit=round(total_profit, 2),
        cash_sales=round(cash_sales, 2),
        credit_sales=round(credit_sales, 2),
        inventory_value=round(inventory_value, 2),
        total_transactions=len(sales),
        total_products=Product.query.count(),
        total_customers=active_customers_query().count(),
        top_product=top_product,
        low_stock=low_stock,
        total_expenses=round(total_expenses, 2),
        net_profit=round(net_profit, 2),
    )

@app.route("/audit")
@access_required("audit")
def audit():

    return render_template(
        "audit.html"
    )

@app.route("/audit/today")
@access_required("audit")
def audit_today():

    today = date.today()

    product_ids = set()

    for sale in active_sales_query().all():

        if sale.created_at.date() == today:

            product_ids.add(
                sale.product_id
            )

    for item in DamagedItem.query.all():

        if (
            item.damaged_date
            and
            item.damaged_date == today
        ):

            product_ids.add(
                item.product_id
            )

    logs = Log.query.all()

    for log in logs:

        if (
                log.type == "INVENTORY"
                and
                log.created_at.date() == today
        ):

            for product in Product.query.all():

                if product.name in (
                        log.details or ""
                ):
                    product_ids.add(
                        product.id
                    )

    products = list(product_ids)

    if not products:
        return render_template(
            "audit_empty.html",
            title="جرد مبيعات اليوم",
            message="لا توجد عناصر بحاجة للجرد اليوم"
        )
    log_action(

        "بدء جرد مبيعات اليوم",

        f"عدد العناصر: {len(products)}",

        "INVENTORY"

    )
    if session.get(
            "audit_active",
            False
    ):
        reviewed = len(
            session.get(
                "audit_results",
                {}
            )
        )

        total = session.get(
            "audit_total_items",
            0
        )

        log_action(

            "لم يكتمل جرد مبيعات اليوم",

            f"تمت مراجعة: {reviewed} / {total}",

            "INVENTORY"

        )

        db.session.commit()
    session[
        "audit_products"
    ] = products

    session[
        "audit_total_items"
    ] = len(products)

    session[
        "audit_completed"
    ] = False

    session[
        "audit_type"
    ] = "today"

    session[
        "audit_results"
    ] = {}

    session[
        "audit_active"
    ] = True

    return redirect(
        url_for(
            "audit_today_run",
            index=0
        )
    )

@app.route(
    "/audit/today/<int:index>/<answer>"
)
@access_required("audit")
def audit_today_answer(
    index,
    answer
):

    products = session.get(
        "audit_products",
        []
    )

    results = session.get(
        "audit_results",
        {}
    )

    if index < len(products):

        results[
            str(products[index])
        ] = answer

        session[
            "audit_last_index"
        ] = index

    elif index == len(products):

        results["cash"] = answer

    session[
        "audit_results"
    ] = results

    session[
        "audit_active"
    ] = True

    session[
        "audit_total_items"
    ] = len(products)

    next_index = index + 1

    return redirect(
        url_for(
            "audit_today_run",
            index=next_index
        )
    )

@app.route(
    "/audit/today/run/<int:index>"
)
@access_required("audit")
def audit_today_run(index):

    products = session.get(
        "audit_products",
        []
    )

    if index == len(products):

        cash_sales = 0

        for sale in active_sales_query().all():

            if (
                    sale.created_at.date()
                    ==
                    date.today()
                    and
                    sale.payment_method == "cash"
            ):
                cash_sales += sale.sell_price

        customer_deposits = 0

        for transaction in CustomerTransaction.query.all():

            if (
                    transaction.created_at.date()
                    ==
                    date.today()
                    and
                    transaction.amount > 0
            ):
                customer_deposits += transaction.amount

        expected_cash = round(
            cash_sales +
            customer_deposits,
            2
        )

        return render_template(

            "audit_run.html",

            icon="💰",

            title="النقدية",

            label="النقد المتوقع",

            value=f"{expected_cash} د.أ",

            current_index=index,

            total_items=len(products) + 1,

            progress=100

        )

    if index > len(products):

        results = session.get(
            "audit_results",
            {}
        )

        mismatches = []

        for product_id, answer in results.items():

            if answer != "no":
                continue

            if product_id == "cash":

                cash_sales = 0

                for sale in active_sales_query().all():

                    if (
                            sale.created_at.date()
                            ==
                            date.today()
                            and
                            sale.payment_method == "cash"
                    ):
                        cash_sales += sale.sell_price

                customer_deposits = 0

                for transaction in CustomerTransaction.query.all():

                    if (
                            transaction.created_at.date()
                            ==
                            date.today()
                            and
                            transaction.amount > 0
                    ):
                        customer_deposits += transaction.amount

                expected_cash = round(
                    cash_sales +
                    customer_deposits,
                    2
                )

                mismatches.append({
                    "name": "💰 النقدية",
                    "expected": expected_cash
                })

                continue

            product = Product.query.get(
                int(product_id)
            )

            inventory = Inventory.query.filter_by(
                product_id=product.id
            ).first()

            mismatches.append({

                "name":
                    f"{product.category.icon} {product.name}",

                "expected":
                    inventory.quantity if inventory else 0

            })

        details = []

        details.append(
            f"عدد العناصر: {len(products)}"
        )

        details.append(
            f"عدد الاختلافات: {len(mismatches)}"
        )

        for item in mismatches:
            details.append(
                item["name"]
            )

        log_action(

            "اكتمل الجرد الكامل"
            if session.get(
                "audit_type"
            ) == "full"
            else
            "اكتمل جرد مبيعات اليوم",

            "\n".join(details),

            "INVENTORY"

        )
        session[
            "audit_completed"
        ] = True

        session[
            "audit_active"
        ] = False

        db.session.commit()

        return render_template(
            "audit_result.html",
            mismatches=mismatches
        )

    inventory = Inventory.query.filter_by(
        product_id=products[index]
    ).first()

    progress = round(
        ((index + 1) / len(products))
        * 100
    )

    return render_template(

        "audit_run.html",

        icon=inventory.product.category.icon,

        title=inventory.product.name,

        label="المخزون المتوقع",

        value=inventory.quantity,

        current_index=index,

        total_items=len(products),

        progress=progress

    )


@app.route(
    "/audit/today/back/<int:index>"
)
@access_required("audit")
def audit_today_back(index):

    previous_index = max(
        0,
        index - 1
    )

    products = session.get(
        "audit_products",
        []
    )

    results = session.get(
        "audit_results",
        {}
    )

    if previous_index < len(products):

        results.pop(
            str(products[
                previous_index
            ]),
            None
        )

    session[
        "audit_results"
    ] = results

    return redirect(

        url_for(
            "audit_today_run",
            index=previous_index
        )

    )


@app.route("/audit/full")
@access_required("audit")
def audit_full():

    if session.get(
        "audit_active",
        False
    ):

        reviewed = len(
            session.get(
                "audit_results",
                {}
            )
        )

        total = session.get(
            "audit_total_items",
            0
        )

        log_action(

            "لم يكتمل جرد كامل",

            f"تمت مراجعة: {reviewed} / {total}",

            "INVENTORY"

        )

        db.session.commit()

    inventory_items = Inventory.query.all()

    products = []

    for item in inventory_items:

        if item.quantity >= 0:

            products.append(
                item.product_id
            )

    if not products:

        return render_template(
            "audit_empty.html",
            title="الجرد الكامل",
            message="لا يوجد مخزون للجرد"
        )

    log_action(

        "بدء الجرد الكامل",

        f"عدد العناصر: {len(products)}",

        "INVENTORY"

    )

    db.session.commit()

    session[
        "audit_products"
    ] = products

    session[
        "audit_results"
    ] = {}

    session[
        "audit_active"
    ] = True

    session[
        "audit_total_items"
    ] = len(products)

    session[
        "audit_type"
    ] = "full"

    return redirect(
        url_for(
            "audit_today_run",
            index=0
        )
    )

@app.route("/audit/abandon")
@access_required("audit")
def audit_abandon():

    if session.get(
        "audit_completed",
        False
    ):
        return "", 204

    products = session.get(
        "audit_products",
        []
    )

    results = session.get(
        "audit_results",
        {}
    )

    total = session.get(
        "audit_total_items",
        len(products)
    )

    reviewed = len(results)

    if reviewed == 0:
        return "", 204

    log_action(

        "لم يكتمل جرد مبيعات اليوم",

        f"تمت مراجعة: {reviewed} / {total}",

        "INVENTORY"

    )

    db.session.commit()

    session[
        "audit_completed"
    ] = True

    return "", 204


@app.route("/audit/product")
@access_required("audit")
def audit_product_review():

    categories = Category.query.order_by(
        Category.name
    ).all()

    products = Product.query.order_by(
        Product.name
    ).all()

    return render_template(

        "audit_product_review.html",

        categories=categories,

        products=products

    )

@app.route("/audit/product")
@access_required("audit")
def audit_product():

    categories = Category.query.order_by(
        Category.name
    ).all()

    products = Product.query.order_by(
        Product.name
    ).all()

    return render_template(
        "audit_product_review.html",
        categories=categories,
        products=products
    )

@app.route("/audit/product-history")
@access_required("audit")
def audit_product_history():

    product_id = int(
        request.args.get(
            "product_id"
        )
    )

    product = Product.query.get_or_404(
        product_id
    )
    period = request.args.get(
        "period",
        "month"
    )

    today = date.today()

    start_date = None

    if period == "today":

        start_date = datetime.combine(
            today,
            datetime.min.time()
        )

    elif period == "week":

        start_date = datetime.combine(
            today - timedelta(
                days=today.weekday()
            ),
            datetime.min.time()
        )

    elif period == "month":

        start_date = datetime.combine(
            date(
                today.year,
                today.month,
                1
            ),
            datetime.min.time()
        )

    history = []

    sales_query = Sale.query.filter_by(
        product_id=product_id
    )

    if start_date:
        sales_query = sales_query.filter(
            Sale.created_at >= start_date
        )

    for sale in sales_query.all():
        history.append({

            "date":
                sale.created_at,

            "icon":
                "💵"
                if sale.payment_method == "cash"
                else "🧾",

            "title":
                "بيع نقدي"
                if sale.payment_method == "cash"
                else "بيع آجل",

            "change": -1

        })

    damaged_query = DamagedItem.query.filter_by(
        product_id=product_id
    )

    if start_date:
        damaged_query = damaged_query.filter(
            DamagedItem.damaged_date
            >= start_date.date()
        )

    for item in damaged_query.all():

        history.append({

            "date":
                item.damaged_date
                or item.created_at.date(),

            "icon":
                "⚠️",

            "title":
                "تالف",

            "change":
                -item.quantity

        })

    logs_query = Log.query.filter_by(
        type="INVENTORY"
    )

    if start_date:
        logs_query = logs_query.filter(
            Log.created_at >= start_date
        )

    logs = logs_query.all()

    for log in logs:

        if product.name not in (
            log.details or ""
        ):
            continue

        if log.action == "إضافة مخزون":

            try:

                qty = int(
                    log.details.split(
                        "+"
                    )[-1]
                )

            except:

                qty = 0

            history.append({

                "date":
                    log.created_at,

                "icon":
                    "📦",

                "title":
                    "إضافة مخزون",

                "change":
                    qty

            })

        elif log.action == "تعديل مخزون":

            try:

                old_qty = int(
                    log.details
                    .split("|")[1]
                    .split("→")[0]
                    .strip()
                )

                new_qty = int(
                    log.details
                    .split("→")[1]
                    .strip()
                )

                diff = (
                    new_qty
                    -
                    old_qty
                )

            except:

                diff = 0

                new_qty = 0

            history.append({

                "date":
                    log.created_at,

                "icon":
                    "🛠",

                "title":
                    "تعديل مخزون",

                "change":
                    diff,

                "final":
                    new_qty,

                "old":
                    old_qty

            })

    history.sort(
        key=lambda x: x["date"],
        reverse=True
    )

    inventory = Inventory.query.filter_by(
        product_id=product_id
    ).first()

    current_total = (
        inventory.quantity
        if inventory
        else 0
    )

    for row in history:

        row["running_total"] = current_total

        if row["title"] == "تعديل مخزون":

            current_total = row["old"]

        elif row["title"] == "إضافة مخزون":

            current_total -= row["change"]

        elif row["title"] in [
            "بيع نقدي",
            "بيع آجل",
            "تالف"
        ]:

            current_total += abs(
                row["change"]
            )

    return render_template(

        "audit_product_history.html",

        product=product,

        history=history

    )

@app.route("/expenses")
@access_required("expenses")
def expenses():

    period = request.args.get(
        "period",
        ""
    )

    from_date = request.args.get(
        "from_date",
        ""
    )

    to_date = request.args.get(
        "to_date",
        ""
    )

    expenses_query = Expense.query

    expenses_query = Expense.apply_date_filter(
        expenses_query,
        period=period,
        from_date=from_date,
        to_date=to_date
    )

    expenses = expenses_query.order_by(
        Expense.expense_date.desc(),
        Expense.created_at.desc()
    ).all()

    return render_template(
        "expenses.html",
        expenses=expenses,
        period=period,
        from_date=from_date,
        to_date=to_date,
        today=date.today().strftime("%Y-%m-%d")
    )

@app.route(
    "/expenses/add",
    methods=["POST"]
)
@access_required("expenses")
def add_expense():

    expense_date_str = request.form.get(
        "expense_date"
    )

    expense = Expense(

        title=request.form.get(
            "title"
        ),

        amount=float(
            request.form.get(
                "amount"
            )
        ),

        expense_date=datetime.strptime(
            expense_date_str,
            "%Y-%m-%d"
        ).date()
    )

    db.session.add(expense)
    log_action(
        "إضافة مصروف",
        f"{expense.title} - {expense.amount} د.أ - {expense_date_str}",
        "EXPENSE"
    )

    db.session.commit()

    return redirect(
        "/expenses"
    )


@app.route(
    "/products/delete/<int:product_id>"
)
@access_required("products")
def delete_product(product_id):

    product = Product.query.get_or_404(
        product_id
    )
    period = request.args.get(
        "period",
        "month"
    )

    today = date.today()

    start_date = None

    if period == "today":

        start_date = datetime.combine(
            today,
            datetime.min.time()
        )

    elif period == "week":

        start_date = datetime.combine(
            today - timedelta(
                days=today.weekday()
            ),
            datetime.min.time()
        )

    elif period == "month":

        start_date = datetime.combine(
            date(
                today.year,
                today.month,
                1
            ),
            datetime.min.time()
        )

    log_action(
        "حذف منتج",
        product.name,
        "PRODUCT"
    )

    Inventory.query.filter_by(
        product_id=product_id
    ).delete()

    DamagedItem.query.filter_by(
        product_id=product_id
    ).delete()

    db.session.delete(product)

    db.session.commit()

    return redirect("/products")

@app.route(
    "/products/edit/<int:product_id>",
    methods=["GET", "POST"]
)
@access_required("products")
def edit_product(product_id):

    product = Product.query.get_or_404(
        product_id
    )

    categories = Category.query.all()

    if request.method == "POST":
        old_name = product.name

        old_price = product.sell_price
        old_cost = product.cost_price
        product.name = request.form.get(
            "name"
        )

        product.sell_price = float(
            request.form.get("price")
        )

        product.cost_price = float(
            request.form.get(
                "cost_price"
            )
        )

        product.category_id = int(
            request.form.get(
                "category_id"
            )
        )

        log_action(

            "تعديل منتج",

            f"{old_name} | بيع:{old_price} | تكلفة:{old_cost} → {product.name} | بيع:{product.sell_price} | تكلفة:{product.cost_price}",

            "PRODUCT"

        )

        db.session.commit()

        return redirect("/products")

    return render_template(
        "edit_product.html",
        product=product,
        categories=categories
    )



@app.route(
    "/categories/delete/<int:category_id>"
)
@access_required("categories")
def delete_category(category_id):

    category = Category.query.get_or_404(
        category_id
    )

    products_count = Product.query.filter_by(
        category_id=category.id
    ).count()

    if products_count > 0:

        return """
        <h1>
        لا يمكن حذف التصنيف لأنه يحتوي على منتجات
        </h1>
        """
    log_action(
        "حذف تصنيف",
        category.name,
        "CATEGORY"
    )
    db.session.delete(category)

    db.session.commit()

    return redirect("/categories")


@app.route(
    "/categories/edit/<int:category_id>",
    methods=["GET", "POST"]
)
@access_required("categories")
def edit_category(category_id):

    category = Category.query.get_or_404(
        category_id
    )

    if request.method == "POST":
        old_name = category.name
        category.name = request.form.get(
            "name"
        )

        category.icon = request.form.get(
            "icon"
        )
        log_action(

            "تعديل تصنيف",

            f"{old_name} → {category.name}",

            "CATEGORY"

        )
        db.session.commit()

        return redirect(
            "/categories"
        )

    return render_template(
        "edit_category.html",
        category=category
    )


@app.route("/search")
def search_products():

    if "user_id" not in session:
        return redirect(url_for("login"))

    query = request.args.get(
        "q",
        ""
    )

    products = Product.query.filter(
        Product.name.contains(query)
    ).all()

    return render_template(
        "search_results.html",
        products=products,
        query=query
    )

@app.route(
    "/sales/void/<int:sale_id>"
)
@access_required("sales_history")
def void_sale(sale_id):

    sale = Sale.query.get_or_404(
        sale_id
    )

    if sale.voided:
        return redirect("/sales-history")

    void_sale_record(sale)

    log_action(

        "إلغاء عملية بيع",

        f"{sale_product_name(sale)} - {sale.sell_price} د.أ",

        "SECURITY"

    )
    db.session.commit()

    return redirect(
        "/accounting"
    )


@app.route(
    "/sale-confirm/<int:product_id>"
)
def sale_confirm(product_id):

    if "user_id" not in session:
        return redirect(url_for("login"))

    product = Product.query.get_or_404(
        product_id
    )

    return render_template(
        "sale_confirm.html",
        product=product
    )


@app.route(
    "/customer/<int:customer_id>/buy-confirm/<int:product_id>"
)
def customer_buy_confirm(
    customer_id,
    product_id
):

    customer = get_active_customer(
        customer_id
    )

    product = Product.query.get_or_404(
        product_id
    )

    return render_template(
        "customer_buy_confirm.html",
        customer=customer,
        product=product
    )

@app.template_filter("jordan_time")
def jordan_time(dt):

    if not dt:
        return ""

    period = "صباحاً"

    if dt.hour >= 12:
        period = "مساءً"

    return (
        dt.strftime(
            "%d/%m/%Y %I:%M"
        )
        + " "
        + period
    )

@app.template_filter("d2")
def format_d2(value):
    if value is None or value == "":
        return "0"
    try:
        num = round(float(value), 2)
        if num == int(num):
            return str(int(num))
        return f"{num:.2f}"
    except (TypeError, ValueError):
        return str(value)

@app.route(
    "/expenses/delete/<int:expense_id>"
)
@access_required("expenses")
def delete_expense(expense_id):

    expense = Expense.query.get_or_404(
        expense_id
    )
    log_action(
        "حذف مصروف",
        f"{expense.title} - {expense.amount} د.أ",
        "EXPENSE"
    )
    db.session.delete(expense)

    db.session.commit()

    return redirect("/expenses")


@app.route(
    "/expenses/edit/<int:expense_id>",
    methods=["GET", "POST"]
)
@access_required("expenses")
def edit_expense(expense_id):

    expense = Expense.query.get_or_404(
        expense_id
    )

    if request.method == "POST":

        old_title = expense.title

        old_amount = expense.amount

        expense.title = request.form.get(
            "title"
        )

        expense.amount = float(
            request.form.get(
                "amount"
            )
        )

        expense_date_str = request.form.get(
            "expense_date"
        )

        if expense_date_str:
            expense.expense_date = (
                datetime.strptime(
                    expense_date_str,
                    "%Y-%m-%d"
                ).date()
            )

        log_action(
            "تعديل مصروف",
            f"{old_title} ({old_amount} د.أ) → {expense.title} ({expense.amount} د.أ)",
            "EXPENSE"
        )

        db.session.commit()

        return redirect(
            "/expenses"
        )

    return render_template(
        "edit_expense.html",
        expense=expense
    )


@app.route(
    "/inventory/delete/<int:item_id>"
)
@access_required("inventory")
def delete_inventory(item_id):

    item = Inventory.query.get_or_404(
        item_id
    )
    log_action(
        "حذف مخزون",
        f"{item.product.name if item.product else 'منتج محذوف'} ({item.quantity})",
        "INVENTORY"
    )
    db.session.delete(item)

    db.session.commit()

    return redirect("/inventory")


@app.route(
    "/inventory/edit/<int:item_id>",
    methods=["GET", "POST"]
)
@access_required("inventory")
def edit_inventory(item_id):

    item = Inventory.query.get_or_404(
        item_id
    )

    if request.method == "POST":

        old_quantity = item.quantity

        new_quantity = int(
            request.form.get(
                "quantity"
            )
        )

        item.quantity = new_quantity

        log_action(
            "تعديل مخزون",
            f"{item.product.name if item.product else 'منتج محذوف'} | {old_quantity} → {new_quantity}",
            "INVENTORY"
        )

        db.session.commit()

        return redirect(
            "/inventory"
        )

    return render_template(
        "edit_inventory.html",
        item=item
    )


@app.route("/damaged")
@access_required("damaged")
def damaged():

    period = request.args.get(
        "period",
        ""
    )

    from_date = request.args.get(
        "from_date",
        ""
    )

    to_date = request.args.get(
        "to_date",
        ""
    )

    categories = Category.query.all()

    damaged_query = DamagedItem.query

    damaged_query = DamagedItem.apply_date_filter(
        damaged_query,
        period=period,
        from_date=from_date,
        to_date=to_date
    )

    damaged_items = damaged_query.order_by(
        DamagedItem.damaged_date.desc(),
        DamagedItem.created_at.desc()
    ).all()

    products = Product.query.order_by(
        Product.name
    ).all()

    return render_template(
        "damaged.html",
        categories=categories,
        products=products,
        damaged_items=damaged_items,
        period=period,
        from_date=from_date,
        to_date=to_date,
        today=date.today().strftime("%Y-%m-%d")
    )

@app.route(
    "/damaged/add",
    methods=["POST"]
)
@access_required("damaged")
def add_damaged():

    product_id = int(
        request.form.get(
            "product_id"
        )
    )

    quantity = int(
        request.form.get(
            "quantity"
        )
    )

    inventory = Inventory.query.filter_by(
        product_id=product_id
    ).first()

    if not inventory:

        return redirect(
            "/damaged"
        )

    if quantity > inventory.quantity:

        return redirect(
            "/damaged"
        )

    product = Product.query.get(
        product_id
    )

    damaged_date_str = request.form.get(
        "damaged_date"
    )

    damaged_date = datetime.strptime(
        damaged_date_str,
        "%Y-%m-%d"
    ).date()

    existing = DamagedItem.query.filter_by(
        product_id=product_id
    ).first()

    if existing:

        old_value = (
            existing.quantity * existing.cost_price
        )
        new_value = (
            quantity * product.cost_price
        )

        existing.quantity += quantity
        existing.damaged_date = damaged_date

        if existing.quantity > 0:
            existing.cost_price = (
                old_value + new_value
            ) / existing.quantity

    else:

        damaged = DamagedItem(
            product_id=product_id,
            quantity=quantity,
            cost_price=product.cost_price,
            damaged_date=damaged_date
        )

        db.session.add(
            damaged
        )

    inventory.quantity -= quantity
    log_action(
        "إضافة تالف",
        f"{product.name} - {quantity} - {damaged_date_str}",
        "DAMAGED"
    )
    db.session.commit()

    return redirect(
        "/damaged"
    )

@app.route(
    "/damaged/edit/<int:item_id>",
    methods=["GET", "POST"]
)
@access_required("damaged")
def edit_damaged(item_id):

    item = DamagedItem.query.get_or_404(
        item_id
    )

    inventory = Inventory.query.filter_by(
        product_id=item.product_id
    ).first()

    if request.method == "POST":
        old_quantity = item.quantity
        new_quantity = int(
            request.form.get(
                "quantity"
            )
        )

        difference = (
            new_quantity -
            item.quantity
        )

        if difference > 0:

            if inventory.quantity < difference:

                return redirect(
                    "/damaged"
                )

            inventory.quantity -= difference

        elif difference < 0:

            inventory.quantity += abs(
                difference
            )

        if new_quantity == 0:

            db.session.delete(
                item
            )

        else:

            item.quantity = (
                new_quantity
            )

        damaged_date_str = request.form.get(
            "damaged_date"
        )

        if damaged_date_str:
            item.damaged_date = (
                datetime.strptime(
                    damaged_date_str,
                    "%Y-%m-%d"
                ).date()
            )

        log_action(
            "تعديل تالف",
            f"{item.product.name} | {old_quantity} → {new_quantity}",
            "DAMAGED"
        )
        db.session.commit()

        return redirect(
            "/damaged"
        )

    return render_template(
        "edit_damaged.html",
        item=item
    )

@app.route(
    "/customer/<int:customer_id>/edit-balance",
    methods=["GET", "POST"]
)
@access_required("customers")
def edit_customer_balance(
    customer_id
):

    customer = get_active_customer(
        customer_id
    )

    if request.method == "POST":

        old_balance = customer.balance

        new_balance = float(
            request.form.get(
                "balance"
            )
        )

        customer.balance = (
            new_balance
        )

        transaction = CustomerTransaction(

            customer_id=customer.id,

            amount=0,

            transaction_type="admin_edit",

            description=
            f"تعديل إداري للرصيد من {old_balance} إلى {new_balance}"

        )

        db.session.add(
            transaction
        )
        log_action(
            "تعديل رصيد عميل",
            f"{customer.name} | من {old_balance} إلى {new_balance}",
            "حسابات الدين"
        )
        db.session.commit()

        return redirect(
            url_for(
                "customer_details",
                customer_id=customer.id
            )
        )

    return render_template(
        "edit_customer_balance.html",
        customer=customer
    )

@app.route("/sales-history")
@access_required("sales_history")
def sales_history():

    period = request.args.get(
        "period",
        ""
    )

    from_date = request.args.get(
        "from_date"
    )

    to_date = request.args.get(
        "to_date"
    )

    search = request.args.get(
        "search",
        ""
    )

    sales_query = active_sales_query()

    today = datetime.now()

    if period == "today":

        start = datetime(
            today.year,
            today.month,
            today.day
        )

        sales_query = sales_query.filter(
            Sale.created_at >= start
        )

    elif period == "week":

        sales_query = sales_query.filter(
            Sale.created_at >=
            today - timedelta(days=7)
        )

    elif period == "month":

        sales_query = sales_query.filter(
            Sale.created_at >=
            today - timedelta(days=30)
        )

    if from_date:

        sales_query = sales_query.filter(
            Sale.created_at >=
            datetime.strptime(
                from_date,
                "%Y-%m-%d"
            )
        )

    if to_date:

        sales_query = sales_query.filter(
            Sale.created_at <
            datetime.strptime(
                to_date,
                "%Y-%m-%d"
            )
            + timedelta(days=1)
        )

    sales = (
        sales_query
        .order_by(
            Sale.created_at.desc()
        )
        .all()
    )

    if search:

        sales = [

            sale

            for sale in sales

            if search.lower()
            in sale_product_name(sale).lower()

            or (
                sale.user
                and search.lower()
                in sale.user.username.lower()
            )

        ]

    total_sales = 0
    total_profit = 0

    cash_sales = 0
    credit_sales = 0

    for sale in sales:

        total_sales += (
            sale.sell_price
        )

        profit = sale_gross_profit(sale)

        total_profit += profit

        if sale.payment_method == "cash":

            cash_sales += (
                sale.sell_price
            )

        else:

            credit_sales += (
                sale.sell_price
            )

    period_labels = {
        "today": "اليوم",
        "week": "الأسبوع",
        "month": "الشهر",
    }

    return render_template(
        "sales_history.html",

        sales=sales,

        period=period,

        period_labels=period_labels,

        from_date=from_date or "",

        to_date=to_date or "",

        search=search,

        total_transactions=len(
            sales
        ),

        total_sales=round(
            total_sales,
            2
        ),

        total_profit=round(
            total_profit,
            2
        ),

        cash_sales=round(
            cash_sales,
            2
        ),

        credit_sales=round(
            credit_sales,
            2
        ),

        average_sale=round(

            total_sales /
            len(sales),

            2

        ) if sales else 0
    )

@app.route("/logs")
@access_required("logs")
def logs():

    period = request.args.get(
        "period",
        ""
    )

    search = request.args.get(
        "search",
        ""
    )

    selected_user = request.args.get(
        "user",
        ""
    )

    selected_type = request.args.get(
        "type",
        ""
    )

    from_date = request.args.get(
        "from_date",
        ""
    )

    to_date = request.args.get(
        "to_date",
        ""
    )

    sort = request.args.get(
        "sort",
        "desc"
    )

    page = int(
        request.args.get(
            "page",
            1
        )
    )

    logs_query = Log.query

    today = datetime.now()

    if period == "today":

        start = datetime(
            today.year,
            today.month,
            today.day
        )

        logs_query = logs_query.filter(
            Log.created_at >= start
        )

    elif period == "yesterday":

        start = (
            datetime(
                today.year,
                today.month,
                today.day
            )
            -
            timedelta(days=1)
        )

        end = start + timedelta(days=1)

        logs_query = logs_query.filter(
            Log.created_at >= start,
            Log.created_at < end
        )

    elif period == "week":

        logs_query = logs_query.filter(
            Log.created_at >=
            today - timedelta(days=7)
        )

    elif period == "month":

        logs_query = logs_query.filter(
            Log.created_at >=
            today - timedelta(days=30)
        )

    if from_date:

        logs_query = logs_query.filter(
            Log.created_at >=
            datetime.strptime(
                from_date,
                "%Y-%m-%d"
            )
        )

    if to_date:

        logs_query = logs_query.filter(
            Log.created_at <
            datetime.strptime(
                to_date,
                "%Y-%m-%d"
            )
            +
            timedelta(days=1)
        )

    if selected_user:

        logs_query = logs_query.join(
            User
        ).filter(
            User.username ==
            selected_user
        )

    if selected_type:

        logs_query = logs_query.filter(
            Log.type ==
            selected_type
        )

    if search:

        logs_query = logs_query.join(
            User,
            isouter=True
        ).filter(

            db.or_(

                Log.action.contains(
                    search
                ),

                Log.details.contains(
                    search
                ),

                User.username.contains(
                    search
                ),

                Log.type.contains(
                    search
                )

            )

        )

    filtered_query = logs_query

    if sort == "asc":

        logs_query = logs_query.order_by(
            Log.created_at.asc()
        )

    else:

        logs_query = logs_query.order_by(
            Log.created_at.desc()
        )

    per_page = 50

    total_logs = filtered_query.count()

    logs = (
        logs_query
        .offset(
            (page - 1)
            * per_page
        )
        .limit(
            per_page
        )
        .all()
    )

    total_pages = max(
        1,
        (
            total_logs +
            per_page - 1
        ) // per_page
    )

    users = [

        u.username

        for u in

        User.query
        .order_by(
            User.username
        )
        .all()

    ]

    types = [

        row[0]

        for row in

        db.session.query(
            Log.type
        )
            .distinct()
            .all()

        if row[0]

    ]

    type_names = {

        "LOGIN":
            "تسجيل الدخول",

        "SECURITY":
            "الأمان",

        "PRODUCT":
            "المنتجات",

        "CATEGORY":
            "التصنيفات",

        "INVENTORY":
            "المخزون",

        "EXPENSE":
            "المصروفات",

        "DAMAGED":
            "التالف",

        "حسابات الدين":
            "حسابات الدين",

        "الموظفين":
            "الموظفين",

        "SYSTEM":
            "النظام",

        "AUDIT":
            "الجرد"

    }

    failed_count = filtered_query.filter(
        Log.type == "SECURITY"
    ).count()

    today_count = Log.query.filter(
        Log.created_at >=
        datetime(
            today.year,
            today.month,
            today.day
        )
    ).count()
    query_string = request.query_string.decode(
        "utf-8"
    )
    return render_template(

        "logs.html",

        logs=logs,

        users=users,

        types=types,
        type_names=
        type_names,

        page=page,

        total_pages=total_pages,

        total_logs=total_logs,

        today_count=today_count,

        failed_count=failed_count,

        search=search,

        selected_user=
        selected_user,

        selected_type=
        selected_type,

        period=period,

        from_date=
        from_date,

        to_date=
        to_date,

        sort=sort,
        query_string=
        query_string

    )

@app.route("/logs/export")
@access_required("logs")
def export_logs():

    import csv

    from io import StringIO

    output = StringIO()

    writer = csv.writer(
        output
    )

    writer.writerow([

        "ID",

        "Date",

        "User",

        "Type",

        "Action",

        "Details"

    ])

    logs = (
        Log.query
        .order_by(
            Log.created_at.desc()
        )
        .all()
    )

    for log in logs:

        writer.writerow([

            log.id,

            log.created_at.strftime(
                "%Y-%m-%d %H:%M:%S"
            ),

            log.user.username
            if log.user
            else "",

            log.type,

            log.action,

            log.details

        ])

    csv_data = output.getvalue()

    output.close()

    return Response(

        csv_data.encode(
            "utf-8-sig"
        ),

        mimetype=
        "text/csv; charset=utf-8",

        headers={

            "Content-Disposition":

                "attachment; filename=logs.csv"

        }

    )

@app.route("/cart")
def cart():

    if "user_id" not in session:
        return redirect(
            url_for("login")
        )

    customers = active_customers_query().order_by(
        Customer.name
    ).all()

    return render_template(
        "cart.html",
        customers=customers
    )

@app.route(
    "/cart-checkout",
    methods=["POST"]
)
def cart_checkout():

    if "user_id" not in session:

        return {
            "success": False
        }

    data = request.get_json()

    cart = data.get(
        "cart",
        []
    )

    for item in cart:

        product = Product.query.get(
            int(item["id"])
        )

        if not product:
            continue

        inventory = Inventory.query.filter_by(
            product_id=product.id
        ).first()

        qty = int(
            item["qty"]
        )

        if inventory:

            inventory.quantity -= qty

        for i in range(qty):

            sale = Sale(

                product_id=
                product.id,

                user_id=
                session["user_id"],

                sell_price=
                float(
                    item["price"]
                ),

                cost_price=product.cost_price,

                payment_method=
                "cash",

                voided=False,

            )

            db.session.add(
                sale
            )

    db.session.commit()

    return {
        "success": True
    }

@app.route(
    "/cart-credit-checkout",
    methods=["POST"]
)
def cart_credit_checkout():

    if "user_id" not in session:

        return {
            "success": False
        }

    data = request.get_json()

    customer_id = int(
        data["customer_id"]
    )

    customer = get_active_customer(
        customer_id
    )

    cart = data.get(
        "cart",
        []
    )

    total_sale = 0

    for item in cart:

        product = Product.query.get(
            int(item["id"])
        )

        if not product:
            continue

        inventory = Inventory.query.filter_by(
            product_id=product.id
        ).first()

        qty = int(
            item["qty"]
        )

        price = float(
            item["price"]
        )

        total_sale += (
            qty *
            price
        )

        if inventory:

            inventory.quantity -= qty

        for i in range(qty):

            sale = Sale(

                product_id=
                product.id,

                user_id=
                session["user_id"],

                customer_id=
                customer.id,

                sell_price=
                price,

                cost_price=product.cost_price,

                payment_method=
                "credit",

                voided=False,

            )

            db.session.add(
                sale
            )

            transaction = CustomerTransaction(

                customer_id=
                customer.id,

                amount=
                -price,

                transaction_type=
                "sale",

                description=
                f"شراء {product.name}"

            )

            db.session.add(
                transaction
            )

    customer.balance -= total_sale



    db.session.commit()

    return {
        "success": True
    }

@app.route(
    "/direct-sale",
    methods=["POST"]
)
def direct_sale():

    if "user_id" not in session:

        return {
            "success": False
        }

    data = request.get_json()

    product = Product.query.get_or_404(

        int(
            data["product_id"]
        )

    )

    qty = int(
        data["qty"]
    )
    price = float(
        data["price"]
    )

    inventory = Inventory.query.filter_by(

        product_id=
        product.id

    ).first()
    if inventory:
        qty = min(
            qty,
            inventory.quantity
        )


    if inventory:

        inventory.quantity -= qty

    for i in range(qty):

        sale = Sale(

            product_id=
            product.id,

            user_id=
            session["user_id"],

            sell_price=
            price,

            cost_price=product.cost_price,

            payment_method=
            "cash",

            voided=False,

        )

        db.session.add(
            sale
        )

    db.session.commit()

    return {
        "success": True
    }


@app.route("/employees")
@admin_required
def employees():

    users = User.query.filter_by(
        is_active=True
    ).order_by(
        User.username
    ).all()

    return render_template(
        "employees.html",
        users=users,
        app_pages=APP_PAGES,
        default_pages=DEFAULT_EMPLOYEE_PAGES,
        error=request.args.get("error"),
        success=request.args.get("success"),
    )


@app.route(
    "/employees/add",
    methods=["POST"]
)
@admin_required
def add_employee():

    username, username_error = validate_username(
        request.form.get("username")
    )

    password, password_error = validate_password(
        request.form.get("password"),
        required=True
    )

    role = request.form.get(
        "role",
        "employee"
    )

    if role not in ("admin", "employee"):
        role = "employee"

    error = username_error or password_error

    if error:
        return redirect(
            url_for(
                "employees",
                error=error
            )
        )

    if User.query.filter_by(
        username=username,
        is_active=True,
    ).first():
        return redirect(
            url_for(
                "employees",
                error="اسم المستخدم مستخدم بالفعل"
            )
        )

    user = User(
        username=username,
        password=generate_password_hash(
            password
        ),
        role=role,
    )

    db.session.add(user)
    db.session.flush()

    page_keys = DEFAULT_EMPLOYEE_PAGES

    if role == "employee":
        page_keys = request.form.getlist(
            "pages"
        ) or DEFAULT_EMPLOYEE_PAGES

        user.sync_page_permissions(
            page_keys,
            APP_PAGE_KEYS
        )

    log_details = f"{username} | {role}"

    if role == "employee":
        log_details += (
            " | صفحات: "
            + ", ".join(page_keys)
        )

    log_action(
        "إضافة موظف",
        log_details,
        "الموظفين"
    )

    db.session.commit()

    return redirect(
        url_for(
            "employees",
            success="تم إضافة الموظف بنجاح"
        )
    )


@app.route(
    "/employees/<int:user_id>",
    methods=["GET", "POST"]
)
@admin_required
def employee_detail(user_id):

    user = User.query.filter_by(
        id=user_id,
        is_active=True,
    ).first_or_404()

    if user.role == "admin":
        return redirect(url_for("employees"))

    error = None
    success = None

    if request.method == "POST":

        action = request.form.get("action")

        if action == "delete":

            if user.id == session.get("user_id"):
                error = "لا يمكنك حذف حسابك الحالي"

            elif (
                user.role == "admin"
                and count_admins() <= 1
            ):
                error = "لا يمكن حذف آخر مدير في النظام"

            else:

                username = user.username
                role = user.role

                user.is_active = False

                UserPagePermission.query.filter_by(
                    user_id=user.id
                ).delete()

                log_action(
                    "حذف موظف",
                    f"{username} | {role}",
                    "الموظفين"
                )

                db.session.commit()

                return redirect(
                    url_for(
                        "employees",
                        success=(
                            f"تم حذف {username} بنجاح"
                        )
                    )
                )

        elif action == "update":

            new_username, username_error = (
                validate_username(
                    request.form.get("username")
                )
            )

            new_password, password_error = (
                validate_password(
                    request.form.get("password"),
                    required=False
                )
            )

            new_role = request.form.get(
                "role",
                user.role
            )

            if new_role not in (
                "admin",
                "employee"
            ):
                new_role = user.role

            error = (
                username_error
                or password_error
            )

            if not error:

                existing = User.query.filter(
                    User.username == new_username,
                    User.id != user.id,
                ).first()

                if existing:
                    error = (
                        "اسم المستخدم "
                        "مستخدم بالفعل"
                    )

            if not error:

                if (
                    user.role == "admin"
                    and new_role == "employee"
                    and count_admins(
                        exclude_user_id=user.id
                    ) < 1
                ):
                    error = (
                        "لا يمكن تحويل "
                        "آخر مدير إلى موظف"
                    )

            if not error:

                old_username = user.username
                old_role = user.role
                old_page_keys = (
                    user.get_page_keys(APP_PAGE_KEYS)
                    if user.role == "employee"
                    else []
                )

                user.username = new_username
                user.role = new_role

                password_changed = bool(new_password)

                if new_password:
                    user.password = (
                        generate_password_hash(
                            new_password
                        )
                    )

                new_page_keys = old_page_keys

                if new_role == "employee":
                    new_page_keys = (
                        request.form.getlist("pages")
                        or DEFAULT_EMPLOYEE_PAGES
                    )

                    user.sync_page_permissions(
                        new_page_keys,
                        APP_PAGE_KEYS
                    )

                elif old_role == "employee":
                    UserPagePermission.query.filter_by(
                        user_id=user.id
                    ).delete()

                log_parts = [
                    f"المستخدم: {old_username}",
                ]

                if old_username != user.username:
                    log_parts.append(
                        f"اسم جديد: {user.username}"
                    )

                if old_role != user.role:
                    log_parts.append(
                        f"دور: {old_role} → {user.role}"
                    )

                if password_changed:
                    log_parts.append(
                        "تم تغيير كلمة المرور"
                    )

                if (
                    new_role == "employee"
                    and set(old_page_keys)
                    != set(new_page_keys)
                ):
                    log_parts.append(
                        "صفحات: "
                        + ", ".join(new_page_keys)
                    )

                log_action(
                    "تعديل موظف",
                    " | ".join(log_parts),
                    "الموظفين"
                )

                db.session.commit()

                if user.id == session.get("user_id"):
                    session["username"] = (
                        user.username
                    )
                    session["role"] = user.role

                success = "تم حفظ التعديلات بنجاح"

    allowed_pages = user.get_page_keys(
        APP_PAGE_KEYS
    )

    return render_template(
        "employee_detail.html",
        user=user,
        app_pages=APP_PAGES,
        allowed_pages=allowed_pages,
        error=error,
        success=success,
    )


if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=5007,
        debug=True,
        use_reloader=False
    )