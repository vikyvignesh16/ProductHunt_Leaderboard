"""
database/db.py

The foundation of the database layer. This file:
  1. Defines how to connect to the SQLite database (get_engine)
  2. Defines both tables as Python ORM classes (ScrapingRun, Product)
  3. Creates the tables on first run (init_db)
  4. Provides a safe session context manager (get_session)

All other database files import from here.
"""

import os
from contextlib import contextmanager
from datetime import datetime, timezone

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, String, create_engine
from sqlalchemy.orm import DeclarativeBase, Session, relationship


# --- Base class ---
# Every ORM model (table definition) must inherit from Base.
# SQLAlchemy uses Base to keep track of all the tables we define,
# so it knows what to create when we call init_db().
class Base(DeclarativeBase):
    pass


# --- ORM Models (Table Definitions) ---

class ScrapingRun(Base):
    """
    Represents one row in the 'scraping_runs' table.

    Each time we run main.py --date YYYY-MM-DD, one ScrapingRun row is created.
    It records when the run happened, how many products were scraped, and
    whether it succeeded or failed.

    This is the parent table — each product row points back to a run via run_id.
    """

    __tablename__ = "scraping_runs"  # the actual SQL table name

    id = Column(Integer, primary_key=True, autoincrement=True)
    date_scraped = Column(String, nullable=False)          # e.g. "2024-01-15"
    nb_products_scraped = Column(Integer, nullable=True)   # null until run completes
    status = Column(String, nullable=False)                # "success" or "failed"
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))

    # This tells SQLAlchemy that one ScrapingRun can have many Products.
    # cascade="all, delete-orphan" means: if we delete a ScrapingRun row,
    # SQLAlchemy will automatically delete all its linked Product rows too.
    # This is used when we need to re-run a failed scrape — we delete the old
    # run and all its partial data, then start fresh.
    products = relationship("Product", back_populates="run", cascade="all, delete-orphan")


class Product(Base):
    """
    Represents one row in the 'products' table.

    Each product scraped from Product Hunt gets one row here.
    It stores both the raw PH data (name, upvotes, tags, etc.)
    and the Claude AI insights (sector, gtm_friendly, etc.).
    """

    __tablename__ = "products"

    id = Column(Integer, primary_key=True, autoincrement=True)

    # Foreign key — this column stores the id of the ScrapingRun this product belongs to.
    # If the run row is deleted, this product row is also deleted (cascade above).
    run_id = Column(Integer, ForeignKey("scraping_runs.id"), nullable=False)

    # --- Product Hunt data ---
    name = Column(String, nullable=True)
    tagline = Column(String, nullable=True)
    product_hunt_url = Column(String, nullable=True)
    website_url = Column(String, nullable=True)
    logo_url = Column(String, nullable=True)
    launch_year = Column(Integer, nullable=True)
    upvotes = Column(Integer, nullable=True)
    tags = Column(String, nullable=True)       # stored as a comma-separated string, e.g. "AI, Productivity"
    scraped_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))

    # --- Claude AI insights ---
    # All Claude fields are nullable because if the Claude API call fails for a product,
    # we still save the PH data above and set these to null rather than skipping the product entirely.
    claude_description = Column(String, nullable=True)
    sector = Column(String, nullable=True)       # B2B / B2C / D2C / B2B2C / Other
    how_it_works = Column(String, nullable=True)
    industry = Column(String, nullable=True)
    pricing = Column(String, nullable=True)
    uniqueness_factor = Column(String, nullable=True)
    gtm_friendly = Column(Boolean, nullable=True)
    gtm_use_case = Column(String, nullable=True)  # null when gtm_friendly is False

    # The reverse side of the relationship — lets us navigate from a Product back to its run.
    # e.g. product.run.date_scraped
    run = relationship("ScrapingRun", back_populates="products")


# --- Engine ---

def get_engine():
    """
    Creates and returns a SQLAlchemy engine connected to the SQLite database.

    An engine is the starting point for any SQLAlchemy application — it holds
    the database connection details. We read DB_PATH from the environment here
    (not at module load time) so that dotenv has already loaded .env before
    this function is called.

    SQLite is a file-based database — 'sqlite:///./path/to/file.db' is all
    it needs. No server, no password, no port.
    """
    db_path = os.getenv("DB_PATH")
    # create_engine builds the connection. The URL format for SQLite is:
    # sqlite:///  followed by the path to the .db file
    return create_engine(f"sqlite:///{db_path}", echo=False)


# --- Table Creation ---

def init_db() -> None:
    """
    Creates all tables defined above (scraping_runs and products) if they
    don't already exist. Safe to call on every startup — it's a no-op if
    the tables are already there.

    Call this once at the start of main.py before doing anything with the DB.
    """
    engine = get_engine()
    # create_all inspects all classes that inherit from Base and creates
    # the corresponding SQL tables. checkfirst=True (the default) means it
    # won't try to re-create tables that already exist.
    Base.metadata.create_all(engine)


# --- Session Context Manager ---

@contextmanager
def get_session():
    """
    A context manager that opens a database session, yields it to the caller,
    and then commits, rolls back, or closes it automatically.

    Usage:
        with get_session() as session:
            session.add(some_object)
        # commit happens automatically here

    Why a context manager?
    - Without it, every caller would need to remember to call session.commit(),
      session.rollback(), and session.close() manually — easy to forget.
    - The 'with' block guarantees these always happen, even if an exception is raised.
    - If the code inside the 'with' block raises an exception, we roll back (undo)
      any partial changes so the database is never left in a broken state.
    """
    engine = get_engine()
    # Session is the main interface for talking to the database.
    # Think of it as a "shopping basket" — you add, update, or delete objects
    # in the basket, and when you're done, commit() sends everything to the DB at once.
    session = Session(bind=engine)
    try:
        yield session         # hand the session to the caller (the 'as session' part)
        session.commit()      # all changes succeeded — write them to the database
    except Exception:
        session.rollback()    # something went wrong — undo everything since the last commit
        raise                 # re-raise the exception so the caller knows what happened
    finally:
        session.close()       # always close the session to free the DB connection
