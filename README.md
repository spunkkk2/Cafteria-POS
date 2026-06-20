# ☕ كافتيريا الجيم — Gym Cafeteria POS

Flask web app for managing a gym cafeteria: sales, shopping cart, inventory, customer credit, expenses, and reports. Built for Arabic (RTL) with dark/light themes and mobile-friendly layout.

## Features

- **Sales** — Cash and credit checkout, direct sale, product categories
- **Cart** — Add items from categories, cash/credit checkout on `/cart`
- **Customers** — Debt accounts and balance tracking
- **Inventory** — Stock levels, low-stock alerts, damaged items
- **Reports** — Sales history, statistics, accounting, audit (جرد)
- **Admin** — Employee accounts with per-page access control

## Requirements

- Python 3.10+
- Flask
- Flask-SQLAlchemy

## Setup

```bash
git clone https://github.com/spunkkk2/Cafteria-POS.git
cd Cafteria-POS
pip install flask flask-sqlalchemy
```

Create the database folder (SQLite file is created on first run):

```bash
mkdir database
```

Change the secret key in `config.py` before deploying:

```python
SECRET_KEY = "your-secret-key-here"
```

## Run

```bash
python app.py
```

Open **http://127.0.0.1:5007** in your browser.

On first run, a default admin user is created:

| Username | Password  |
|----------|-----------|
| `admin`  | `admin123` |

Change this password after logging in.

## Project structure

```
app.py          # Flask routes and business logic
models.py       # Database models and migrations
config.py       # App configuration
templates/      # HTML templates (Jinja2)
static/         # CSS, icons, PWA manifest
database/       # SQLite database (cafeteria.db)
```

## Notes

- Database path: `database/cafeteria.db`
- Designed for local/single-location use (Flask dev server)
- Do not commit `database/cafeteria.db` or real credentials to GitHub

## License

Private / internal use — add a license if you plan to open-source it.
