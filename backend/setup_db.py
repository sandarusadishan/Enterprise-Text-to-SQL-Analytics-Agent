import sqlite3
import sys
from database.schema import clear_schema_cache

# Force standard output to UTF-8 to prevent charmap UnicodeEncodeError on Windows
if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8')
if hasattr(sys.stderr, 'reconfigure'):
    sys.stderr.reconfigure(encoding='utf-8')

def migrate_orders_table(conn):
    """Checks if the orders table supports ON DELETE CASCADE and migrates it if not"""
    cursor = conn.cursor()
    # Check if orders table exists
    cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='orders'")
    if not cursor.fetchone():
        return
        
    cursor.execute("PRAGMA foreign_key_list(orders)")
    fk_list = cursor.fetchall()
    needs_migration = True
    for fk in fk_list:
        # fk structure: (id, seq, table, from, to, on_update, on_delete, match)
        parent_table = fk[2]
        from_col = fk[3]
        on_delete = fk[6]
        if parent_table == 'customers' and from_col == 'customer_id' and on_delete == 'CASCADE':
            needs_migration = False
            break
            
    if needs_migration:
        print("[Migration] Recreating 'orders' table to add ON DELETE CASCADE...")
        # Disable foreign keys temporarily during schema change
        cursor.execute("PRAGMA foreign_keys = OFF;")
        cursor.execute("ALTER TABLE orders RENAME TO orders_old;")
        cursor.execute('''
        CREATE TABLE orders (
            order_id INTEGER PRIMARY KEY AUTOINCREMENT,
            customer_id INTEGER,
            product_id INTEGER,
            quantity INTEGER,
            total_amount REAL,
            order_date DATE,
            FOREIGN KEY(customer_id) REFERENCES customers(customer_id) ON DELETE CASCADE,
            FOREIGN KEY(product_id) REFERENCES products(product_id) ON DELETE CASCADE
        )
        ''')
        cursor.execute('''
        INSERT INTO orders (order_id, customer_id, product_id, quantity, total_amount, order_date)
        SELECT order_id, customer_id, product_id, quantity, total_amount, order_date FROM orders_old;
        ''')
        cursor.execute("DROP TABLE orders_old;")
        cursor.execute("PRAGMA foreign_keys = ON;")
        print("[Migration] Migration complete!")

def migrate_sessions_table(conn):
    """Checks if sessions table has owner_id column and alters table if missing"""
    cursor = conn.cursor()
    cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='sessions'")
    if not cursor.fetchone():
        return
        
    cursor.execute("PRAGMA table_info(sessions)")
    columns = [col[1] for col in cursor.fetchall()]
    if 'owner_id' not in columns:
        print("[Migration] Adding owner_id column to sessions table...")
        cursor.execute("ALTER TABLE sessions ADD COLUMN owner_id TEXT DEFAULT 'default-owner'")
        conn.commit()
        print("[Migration] Column owner_id added successfully!")

# Database එක සාදා connection එක Open කරගැනීම
conn = sqlite3.connect("company_sales.db")
migrate_orders_table(conn)
migrate_sessions_table(conn)

cursor = conn.cursor()

# 1. Customers Table
cursor.execute('''
CREATE TABLE IF NOT EXISTS customers (
    customer_id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    country TEXT NOT NULL,
    created_at DATE
)
''')

# 2. Products Table
cursor.execute('''
CREATE TABLE IF NOT EXISTS products (
    product_id INTEGER PRIMARY KEY AUTOINCREMENT,
    product_name TEXT NOT NULL,
    category TEXT NOT NULL,
    price REAL NOT NULL
)
''')

# 3. Orders Table
cursor.execute('''
CREATE TABLE IF NOT EXISTS orders (
    order_id INTEGER PRIMARY KEY AUTOINCREMENT,
    customer_id INTEGER,
    product_id INTEGER,
    quantity INTEGER,
    total_amount REAL,
    order_date DATE,
    FOREIGN KEY(customer_id) REFERENCES customers(customer_id) ON DELETE CASCADE,
    FOREIGN KEY(product_id) REFERENCES products(product_id) ON DELETE CASCADE
)
''')

# Sample Data ඇතුළත් කිරීම (මීට කලින් Data නැත්නම් විතරක් Add වේ)
cursor.execute("SELECT COUNT(*) FROM customers")
if cursor.fetchone()[0] == 0:
    cursor.executemany('''
    INSERT INTO customers (name, country, created_at) VALUES (?, ?, ?)
    ''', [
        ('Kasun Perera', 'Sri Lanka', '2025-01-10'),
        ('John Doe', 'USA', '2025-02-15'),
        ('Amali Silva', 'Sri Lanka', '2025-03-01'),
        ('Saman Kumara', 'Sri Lanka', '2025-03-10')
    ])

    cursor.executemany('''
    INSERT INTO products (product_name, category, price) VALUES (?, ?, ?)
    ''', [
        ('Laptop', 'Electronics', 1200.00),
        ('Smart Phone', 'Electronics', 800.00),
        ('Office Chair', 'Furniture', 150.00),
        ('Wireless Mouse', 'Electronics', 25.00)
    ])

    cursor.executemany('''
    INSERT INTO orders (customer_id, product_id, quantity, total_amount, order_date) VALUES (?, ?, ?, ?, ?)
    ''', [
        (1, 1, 1, 1200.00, '2026-01-15'),
        (1, 4, 2, 50.00, '2026-01-20'),
        (2, 2, 1, 800.00, '2026-02-01'),
        (3, 3, 4, 600.00, '2026-02-10'),
        (4, 1, 1, 1200.00, '2026-03-05')
    ])

conn.commit()
conn.close()
clear_schema_cache()
print("Database 'company_sales.db' created and populated with sample data successfully!")