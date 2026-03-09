"""
Database Reset Utility — Hybrid Architecture
=============================================
HYBRID:
  - MySQL  (Cloudways) → truncates voters table
  - MongoDB (Atlas)    → drops generated_voters, stats, OTP, etc.
  - Cloudinary         → deletes all photos and cards

Usage:
    python reset_all.py
"""
import os
import json
from dotenv import load_dotenv

load_dotenv()

# ── Cloudinary reset ──────────────────────────────────────────────
import cloudinary
import cloudinary.api

cloudinary.config(
    cloud_name = os.getenv("CLOUDINARY_CLOUD_NAME"),
    api_key    = os.getenv("CLOUDINARY_API_KEY"),
    api_secret = os.getenv("CLOUDINARY_API_SECRET"),
    secure     = True,
)

card_folder  = os.getenv("CLOUDINARY_CARDS_FOLDER", "generated_cards")
photo_folder = os.getenv("CLOUDINARY_PHOTO_FOLDER", "member_photos")

try:
    print("Deleting Cloudinary resources...")
    res1 = cloudinary.api.delete_resources_by_prefix(card_folder)
    print(f"Deleted cards: {res1}")
    res2 = cloudinary.api.delete_resources_by_prefix(photo_folder)
    print(f"Deleted photos: {res2}")
except Exception as e:
    print(f"Cloudinary delete error: {e}")

# ── MySQL reset — voters table only ───────────────────────────────
from sqlalchemy import create_engine, text

MYSQL_HOST     = os.getenv("MYSQL_HOST", "localhost")
MYSQL_PORT     = os.getenv("MYSQL_PORT", "3306")
MYSQL_USER     = os.getenv("MYSQL_USER", "root")
MYSQL_PASSWORD = os.getenv("MYSQL_PASSWORD", "")
MYSQL_DB       = os.getenv("MYSQL_DB", "voter_id_generator")

mysql_engine = create_engine(
    f"mysql+pymysql://{MYSQL_USER}:{MYSQL_PASSWORD}@{MYSQL_HOST}:{MYSQL_PORT}/{MYSQL_DB}?charset=utf8mb4"
)

print("\nTruncating MySQL voters table...")
try:
    with mysql_engine.connect() as conn:
        conn.execute(text("SET FOREIGN_KEY_CHECKS = 0"))
        conn.execute(text("TRUNCATE TABLE `voters`"))
        conn.execute(text("SET FOREIGN_KEY_CHECKS = 1"))
        conn.commit()
        row = conn.execute(text(
            "SELECT ROUND(SUM(data_length + index_length) / 1024 / 1024, 2) "
            "FROM information_schema.tables WHERE table_schema = :db"
        ), {"db": MYSQL_DB}).fetchone()
        print(f"  Truncated: voters")
        print(f"[MySQL: {MYSQL_DB}] Size after reset: {float(row[0] or 0)} MB")
except Exception as e:
    print(f"MySQL reset error: {e}")

# ── MongoDB reset — generated voters, stats, OTP, etc. ───────────
import certifi
from pymongo import MongoClient

GEN_MONGO_URI     = os.getenv("GEN_MONGO_URI")
GEN_MONGO_DB_NAME = os.getenv("GEN_MONGO_DB_NAME", "generated_voters")

if GEN_MONGO_URI:
    gen_client = MongoClient(GEN_MONGO_URI, tlsCAFile=certifi.where())
    gen_db     = gen_client[GEN_MONGO_DB_NAME]

    collections_to_drop = [
        os.getenv("GEN_MONGO_COLLECTION", "generated_voters"),
        os.getenv("MONGO_STATS_COLLECTION", "generation_stats"),
        "otp_sessions",
        "verified_mobiles",
        "volunteer_requests",
        "booth_agent_requests",
    ]

    print("\nDropping MongoDB collections...")
    for col_name in collections_to_drop:
        if col_name in gen_db.list_collection_names():
            gen_db.drop_collection(col_name)
            print(f"  Dropped: {col_name}")
        else:
            print(f"  Skipped (not found): {col_name}")

    try:
        stats = gen_db.command("dbstats")
        size_mb = round(stats.get("storageSize", 0) / (1024 * 1024), 2)
        data_mb = round(stats.get("dataSize", 0) / (1024 * 1024), 2)
        print(f"[MongoDB: {GEN_MONGO_DB_NAME}] Storage: {size_mb} MB, Data: {data_mb} MB")
    except Exception as e:
        print(f"Could not get MongoDB stats: {e}")
else:
    print("No GEN_MONGO_URI set — skipping MongoDB reset.")

# ── Reset local stats JSON ────────────────────────────────────────
stats_file = os.path.join(os.path.dirname(__file__), "data", "generation_stats.json")
if os.path.exists(stats_file):
    with open(stats_file, "w") as f:
        json.dump({}, f)
    print("Reset local generation_stats.json.")

print("\n✅ Reset complete — voters truncated (MySQL), generated data dropped (MongoDB), Cloudinary cleared.")
