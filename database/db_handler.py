import os
import psycopg2
from config.settings import DATABASE_URL

def get_connection():
    """Menggunakan PostgreSQL jika DATABASE_URL ada, fallback ke SQLite jika lokal."""
    if DATABASE_URL:
        return psycopg2.connect(DATABASE_URL)
    else:
        import sqlite3
        os.makedirs("data", exist_ok=True)
        return sqlite3.connect("data/data_bot.db")

def init_db():
    conn = get_connection()
    cursor = conn.cursor()
    
    try:
        if DATABASE_URL:
            # DDL khusus PostgreSQL
            cursor.execute("""
            CREATE TABLE IF NOT EXISTS visited_news (
                id SERIAL PRIMARY KEY,
                article_url TEXT UNIQUE NOT NULL,
                title TEXT NOT NULL,
                source TEXT NOT NULL,
                sentiment TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            """)
        else:
            # DDL khusus SQLite
            cursor.execute("""
            CREATE TABLE IF NOT EXISTS visited_news (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                article_url TEXT UNIQUE NOT NULL,
                title TEXT NOT NULL,
                source TEXT NOT NULL,
                sentiment TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            """)
        conn.commit()
    finally:
        conn.close()

def is_url_visited(url: str) -> bool:
    conn = get_connection()
    cursor = conn.cursor()
    
    try:
        placeholder = "%s" if DATABASE_URL else "?"
        cursor.execute(f"SELECT 1 FROM visited_news WHERE article_url = {placeholder}", (url,))
        result = cursor.fetchone()
        return result is not None
    finally:
        conn.close()

def save_news(url: str, title: str, source: str, sentiment: str):
    conn = get_connection()
    cursor = conn.cursor()
    
    try:
        if DATABASE_URL:
            # Syntax ON CONFLICT untuk PostgreSQL
            query = """
            INSERT INTO visited_news (article_url, title, source, sentiment) 
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (article_url) DO NOTHING;
            """
            cursor.execute(query, (url, title, source, sentiment))
        else:
            # Syntax INSERT OR IGNORE untuk SQLite
            cursor.execute(
                "INSERT OR IGNORE INTO visited_news (article_url, title, source, sentiment) VALUES (?, ?, ?, ?)",
                (url, title, source, sentiment)
            )
        conn.commit()
    finally:
        conn.close()

def cleanup_old_news(days: int = 7):
    """Menghapus record berita lama (default: lebih lama dari 7 hari)."""
    conn = get_connection()
    cursor = conn.cursor()
    
    try:
        if DATABASE_URL:
            # PostgreSQL dengan Parameterized Interval
            query = "DELETE FROM visited_news WHERE created_at < NOW() - (%s || ' days')::INTERVAL;"
            cursor.execute(query, (str(days),))
        else:
            # SQLite DATETIME Function
            query = f"DELETE FROM visited_news WHERE created_at < DATETIME('now', '-{days} days');"
            cursor.execute(query)
            
        conn.commit()
    finally:
        conn.close()