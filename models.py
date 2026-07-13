from flask_sqlalchemy import SQLAlchemy
from datetime import datetime, date, timedelta
from sqlalchemy import text, func

db = SQLAlchemy()


def upgrade_schema(db_instance):
    """Safely add new columns/tables on existing databases."""
    db_instance.create_all()

    migrations = [
        "ALTER TABLE sales ADD COLUMN customer_id INTEGER",
        "ALTER TABLE logs ADD COLUMN type VARCHAR(50)",
        "ALTER TABLE expenses ADD COLUMN expense_date DATE",
        "ALTER TABLE damaged_items ADD COLUMN damaged_date DATE",
        "ALTER TABLE users ADD COLUMN is_active BOOLEAN DEFAULT 1",
        "ALTER TABLE users ADD COLUMN theme VARCHAR(10) DEFAULT 'dark'",
        "ALTER TABLE sales ADD COLUMN cost_price FLOAT",
        "ALTER TABLE sales ADD COLUMN voided BOOLEAN DEFAULT 0",
        "ALTER TABLE customers ADD COLUMN is_active BOOLEAN DEFAULT 1",
    ]

    for sql in migrations:
        try:
            db_instance.session.execute(text(sql))
            db_instance.session.commit()
        except Exception:
            db_instance.session.rollback()

    try:
        db_instance.session.execute(
            text(
                "UPDATE sales SET cost_price = ("
                "SELECT cost_price FROM products "
                "WHERE products.id = sales.product_id"
                ") WHERE cost_price IS NULL "
                "OR cost_price = 0"
            )
        )
        db_instance.session.commit()
    except Exception:
        db_instance.session.rollback()

    try:
        db_instance.session.execute(
            text(
                "UPDATE sales SET voided=0 "
                "WHERE voided IS NULL"
            )
        )
        db_instance.session.commit()
    except Exception:
        db_instance.session.rollback()

    try:
        db_instance.session.execute(
            text(
                "UPDATE users SET is_active=1 "
                "WHERE is_active IS NULL"
            )
        )
        db_instance.session.commit()
    except Exception:
        db_instance.session.rollback()

    try:
        db_instance.session.execute(
            text(
                "UPDATE users SET theme='dark' "
                "WHERE theme IS NULL OR theme=''"
            )
        )
        db_instance.session.commit()
    except Exception:
        db_instance.session.rollback()

    try:
        db_instance.session.execute(
            text(
                "UPDATE customers SET is_active=1 "
                "WHERE is_active IS NULL"
            )
        )
        db_instance.session.commit()
    except Exception:
        db_instance.session.rollback()

    data_migrations = [
        (
            "UPDATE logs SET type='حسابات الدين' "
            "WHERE type='SYSTEM' AND action IN "
            "('إضافة رصيد', 'تعديل رصيد عميل')"
        ),
        (
            "UPDATE logs SET type='حسابات الدين' "
            "WHERE type='CUSTOMER'"
        ),
        (
            "UPDATE logs SET type='INVENTORY' "
            "WHERE type='AUDIT'"
        ),
        (
            "UPDATE logs SET type='الموظفين' "
            "WHERE type='USER'"
        ),
    ]

    for sql in data_migrations:
        try:
            db_instance.session.execute(text(sql))
            db_instance.session.commit()
        except Exception:
            db_instance.session.rollback()

    try:
        for expense in Expense.query.filter(
            Expense.expense_date.is_(None)
        ).all():
            if expense.created_at:
                expense.expense_date = (
                    expense.created_at.date()
                )

        for item in DamagedItem.query.filter(
            DamagedItem.damaged_date.is_(None)
        ).all():
            if item.created_at:
                item.damaged_date = (
                    item.created_at.date()
                )

        db_instance.session.commit()
    except Exception:
        db_instance.session.rollback()

    default_employee_pages = [
        "home",
        "customers",
        "inventory",
    ]

    try:
        employees = User.query.filter_by(
            role="employee"
        ).all()

        for user in employees:
            has_permissions = UserPagePermission.query.filter_by(
                user_id=user.id
            ).first()

            if has_permissions:
                continue

            for page_key in default_employee_pages:
                db_instance.session.add(
                    UserPagePermission(
                        user_id=user.id,
                        page_key=page_key
                    )
                )

        db_instance.session.commit()
    except Exception:
        db_instance.session.rollback()


def normalize_theme(theme):
    if theme == "light":
        return "light"
    return "dark"


def get_user_theme(user):
    if not user:
        return "dark"
    return normalize_theme(
        getattr(user, "theme", None)
    )


class User(db.Model):
    __tablename__ = "users"

    id = db.Column(db.Integer, primary_key=True)

    username = db.Column(db.String(100), unique=True)

    password = db.Column(db.String(255))

    role = db.Column(db.String(20), default="employee")

    is_active = db.Column(
        db.Boolean,
        default=True
    )

    theme = db.Column(
        db.String(10),
        default="dark"
    )

    page_permissions = db.relationship(
        "UserPagePermission",
        backref="user",
        cascade="all, delete-orphan"
    )

    def get_page_keys(self, all_page_keys):
        if self.role == "admin":
            return list(all_page_keys)
        return [
            p.page_key
            for p in self.page_permissions
        ]

    def sync_page_permissions(self, page_keys, valid_keys):
        validated = [
            key
            for key in page_keys
            if key in valid_keys
        ]
        UserPagePermission.query.filter_by(
            user_id=self.id
        ).delete()
        for key in validated:
            db.session.add(
                UserPagePermission(
                    user_id=self.id,
                    page_key=key
                )
            )


class UserPagePermission(db.Model):
    __tablename__ = "user_page_permissions"

    id = db.Column(db.Integer, primary_key=True)

    user_id = db.Column(
        db.Integer,
        db.ForeignKey("users.id"),
        nullable=False
    )

    page_key = db.Column(
        db.String(50),
        nullable=False
    )

    __table_args__ = (
        db.UniqueConstraint(
            "user_id",
            "page_key",
            name="uq_user_page"
        ),
    )


class Category(db.Model):
    __tablename__ = "categories"

    id = db.Column(db.Integer, primary_key=True)

    name = db.Column(db.String(100))

    icon = db.Column(
        db.String(50),
        default="📦"
    )


class Product(db.Model):
    __tablename__ = "products"

    id = db.Column(db.Integer, primary_key=True)

    name = db.Column(db.String(100))

    sell_price = db.Column(db.Float)

    category_id = db.Column(
        db.Integer,
        db.ForeignKey("categories.id")
    )
    cost_price = db.Column(
        db.Float,
        default=0
    )

    category = db.relationship("Category")


class Inventory(db.Model):
    __tablename__ = "inventory"

    id = db.Column(db.Integer, primary_key=True)

    product_id = db.Column(
        db.Integer,
        db.ForeignKey("products.id")
    )

    quantity = db.Column(db.Integer, default=0)

    cost_price = db.Column(db.Float, default=0)

    product = db.relationship("Product")

class Sale(db.Model):
    __tablename__ = "sales"

    id = db.Column(db.Integer, primary_key=True)

    customer_id = db.Column(
        db.Integer,
        db.ForeignKey("customers.id"),
        nullable=True
    )

    customer = db.relationship(
        "Customer"
    )

    product_id = db.Column(
        db.Integer,
        db.ForeignKey("products.id")
    )

    user_id = db.Column(
        db.Integer,
        db.ForeignKey("users.id")
    )

    sell_price = db.Column(db.Float)

    cost_price = db.Column(
        db.Float,
        nullable=True
    )

    voided = db.Column(
        db.Boolean,
        default=False
    )

    created_at = db.Column(
        db.DateTime,
        default=datetime.now
    )
    payment_method = db.Column(
        db.String(20),
        default="cash"
    )

    product = db.relationship("Product")
    user = db.relationship("User")

class Customer(db.Model):
    __tablename__ = "customers"

    id = db.Column(
        db.Integer,
        primary_key=True
    )

    name = db.Column(
        db.String(100),
        nullable=False
    )

    balance = db.Column(
        db.Float,
        default=0
    )

    is_active = db.Column(
        db.Boolean,
        default=True
    )

class CustomerTransaction(db.Model):
    __tablename__ = "customer_transactions"

    id = db.Column(
        db.Integer,
        primary_key=True
    )

    customer_id = db.Column(
        db.Integer,
        db.ForeignKey("customers.id")
    )

    amount = db.Column(
        db.Float
    )

    transaction_type = db.Column(
        db.String(20)
    )

    description = db.Column(
        db.String(255)
    )

    created_at = db.Column(
        db.DateTime,
        default=datetime.now
    )

    customer = db.relationship(
        "Customer"
    )

class Expense(db.Model):

    __tablename__ = "expenses"

    id = db.Column(
        db.Integer,
        primary_key=True
    )

    title = db.Column(
        db.String(100)
    )

    amount = db.Column(
        db.Float
    )

    created_at = db.Column(
        db.DateTime,
        default=datetime.now
    )

    expense_date = db.Column(
        db.Date,
        nullable=True
    )

    @classmethod
    def effective_date_column(cls):
        return func.coalesce(
            cls.expense_date,
            func.date(cls.created_at)
        )

    @staticmethod
    def effective_date(expense):
        if expense.expense_date:
            return expense.expense_date
        if expense.created_at:
            return expense.created_at.date()
        return None

    @classmethod
    def apply_date_filter(
        cls,
        query,
        period="",
        from_date="",
        to_date=""
    ):
        today = date.today()
        date_col = cls.effective_date_column()

        if period == "today":
            query = query.filter(
                date_col == today
            )

        elif period == "yesterday":
            query = query.filter(
                date_col
                == today - timedelta(days=1)
            )

        elif period == "week":
            query = query.filter(
                date_col
                >= today - timedelta(days=7)
            )

        elif period == "month":
            query = query.filter(
                date_col
                >= today - timedelta(days=30)
            )

        if from_date:
            query = query.filter(
                date_col
                >= datetime.strptime(
                    from_date,
                    "%Y-%m-%d"
                ).date()
            )

        if to_date:
            query = query.filter(
                date_col
                <= datetime.strptime(
                    to_date,
                    "%Y-%m-%d"
                ).date()
            )

        return query

class DamagedItem(db.Model):

    __tablename__ = "damaged_items"

    id = db.Column(
        db.Integer,
        primary_key=True
    )

    product_id = db.Column(
        db.Integer,
        db.ForeignKey("products.id")
    )

    quantity = db.Column(
        db.Integer,
        default=1
    )

    cost_price = db.Column(
        db.Float,
        default=0
    )

    created_at = db.Column(
        db.DateTime,
        default=datetime.now
    )

    damaged_date = db.Column(
        db.Date,
        nullable=True
    )

    product = db.relationship(
        "Product"
    )

    @classmethod
    def effective_date_column(cls):
        return func.coalesce(
            cls.damaged_date,
            func.date(cls.created_at)
        )

    @staticmethod
    def effective_date(item):
        if item.damaged_date:
            return item.damaged_date
        if item.created_at:
            return item.created_at.date()
        return None

    @classmethod
    def apply_date_filter(
        cls,
        query,
        period="",
        from_date="",
        to_date=""
    ):
        today = date.today()
        date_col = cls.effective_date_column()

        if period == "today":
            query = query.filter(
                date_col == today
            )

        elif period == "yesterday":
            query = query.filter(
                date_col
                == today - timedelta(days=1)
            )

        elif period == "week":
            query = query.filter(
                date_col
                >= today - timedelta(days=7)
            )

        elif period == "month":
            query = query.filter(
                date_col
                >= today - timedelta(days=30)
            )

        if from_date:
            query = query.filter(
                date_col
                >= datetime.strptime(
                    from_date,
                    "%Y-%m-%d"
                ).date()
            )

        if to_date:
            query = query.filter(
                date_col
                <= datetime.strptime(
                    to_date,
                    "%Y-%m-%d"
                ).date()
            )

        return query

class Log(db.Model):

    __tablename__ = "logs"

    id = db.Column(
        db.Integer,
        primary_key=True
    )

    user_id = db.Column(
        db.Integer,
        db.ForeignKey("users.id")
    )

    action = db.Column(
        db.String(255)
    )

    details = db.Column(
        db.Text
    )

    created_at = db.Column(
        db.DateTime,
        default=datetime.now
    )

    user = db.relationship(
        "User"
    )
    type = db.Column(
        db.String(50),
        default="SYSTEM"
    )
