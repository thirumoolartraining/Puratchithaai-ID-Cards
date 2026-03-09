"""
Celery Tasks — Voter ID Card Generator v4.0
============================================
HYBRID DATABASE:
  - MySQL  (Cloudways) → voter lookup only (find_voter_by_epic)
  - MongoDB (Atlas)    → generated_voters, generation_stats, referrals
"""
import os
from dotenv import load_dotenv
load_dotenv()

from celery import Celery
from pymongo import MongoClient

# ── MySQL / SQLAlchemy — voter lookup only ────────────────────────
from sqlalchemy import create_engine, Column, Integer, String, Text
from sqlalchemy.orm import declarative_base, sessionmaker

MYSQL_HOST     = os.getenv("MYSQL_HOST", "localhost")
MYSQL_PORT     = os.getenv("MYSQL_PORT", "3306")
MYSQL_USER     = os.getenv("MYSQL_USER", "root")
MYSQL_PASSWORD = os.getenv("MYSQL_PASSWORD", "")
MYSQL_DB       = os.getenv("MYSQL_DB", "voter_id_generator")

_MYSQL_URL = (
    f"mysql+pymysql://{MYSQL_USER}:{MYSQL_PASSWORD}"
    f"@{MYSQL_HOST}:{MYSQL_PORT}/{MYSQL_DB}?charset=utf8mb4"
)
engine       = create_engine(_MYSQL_URL, pool_size=5, max_overflow=10,
                              pool_recycle=1800, pool_pre_ping=True)
Base         = declarative_base()
SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False)

class Voter(Base):
    __tablename__   = 'voters'
    id              = Column(Integer, primary_key=True, autoincrement=True)
    epic_no         = Column(String(50), unique=True, nullable=False)
    name            = Column(String(255))
    assembly        = Column(String(255))
    assembly_number = Column(String(50))
    district        = Column(String(255))
    age             = Column(String(10))
    sex             = Column(String(10))
    relation_type   = Column(String(50))
    relation_name   = Column(String(255))
    mobile          = Column(String(20))
    booth_address   = Column(Text)
    polling_station = Column(String(255))
    part_no         = Column(String(50))
    lat_long        = Column(String(100))
    extra_data      = Column(Text)

def _find_voter_by_epic(epic_no: str) -> dict | None:
    """Look up voter from MySQL voters table."""
    import json as _json
    db = SessionLocal()
    try:
        row = db.query(Voter).filter(Voter.epic_no == epic_no.strip().upper()).first()
        if not row:
            return None
        d = {
            'epic_no': row.epic_no, 'name': row.name,
            'assembly': row.assembly, 'assembly_number': row.assembly_number,
            'district': row.district, 'age': row.age, 'sex': row.sex,
            'relation_type': row.relation_type, 'relation_name': row.relation_name,
            'mobile': row.mobile, 'booth_address': row.booth_address,
            'polling_station': row.polling_station, 'part_no': row.part_no,
            'lat_long': row.lat_long,
        }
        if row.extra_data:
            try:
                d.update(_json.loads(row.extra_data))
            except Exception:
                pass
        return {k: v for k, v in d.items() if v is not None}
    finally:
        db.close()

# ── MongoDB — generated voters, stats, referrals ──────────────────
GEN_MONGO_URI        = os.getenv("GEN_MONGO_URI", "")
GEN_MONGO_DB_NAME    = os.getenv("GEN_MONGO_DB_NAME", "generated_voters")
GEN_MONGO_COLLECTION = os.getenv("GEN_MONGO_COLLECTION", "generated_voters")
MONGO_STATS_COLLECTION = os.getenv("MONGO_STATS_COLLECTION", "generation_stats")

gen_mongo_client  = MongoClient(GEN_MONGO_URI, serverSelectionTimeoutMS=5000,
                                 maxPoolSize=20, retryWrites=True)
gen_db            = gen_mongo_client[GEN_MONGO_DB_NAME]
gen_voters_col    = gen_db[GEN_MONGO_COLLECTION]
stats_col         = gen_db[MONGO_STATS_COLLECTION]

# ── Celery ────────────────────────────────────────────────────────
REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")
celery    = Celery("tasks", broker=REDIS_URL, backend=REDIS_URL)
celery.conf.update(
    task_serializer   = "json",
    result_serializer = "json",
    accept_content    = ["json"],
    timezone          = "Asia/Kolkata",
    task_track_started = True,
)

# ── Cloudinary ────────────────────────────────────────────────────
import cloudinary
import cloudinary.uploader

cloudinary.config(
    cloud_name  = os.getenv("CLOUDINARY_CLOUD_NAME"),
    api_key     = os.getenv("CLOUDINARY_API_KEY"),
    api_secret  = os.getenv("CLOUDINARY_API_SECRET"),
    secure      = True,
)

CLOUDINARY_PHOTO_FOLDER = os.getenv("CLOUDINARY_PHOTO_FOLDER", "member_photos")
CLOUDINARY_CARDS_FOLDER = os.getenv("CLOUDINARY_CARDS_FOLDER", "generated_cards")


@celery.task(bind=True, max_retries=3, default_retry_delay=30)
def generate_card_async(self, epic_no: str, photo_path: str, mobile: str,
                        ptc_code: str, referred_by_ptc: str = None):
    """
    Async card generation task.
    Voter lookup → MySQL | Card/stats storage → MongoDB
    """
    import sys, os
    sys.path.insert(0, os.path.dirname(__file__))

    from generate_cards import generate_card, generate_serial_number
    from security_fixes import hash_pin
    from datetime import datetime, timezone

    db = None
    try:
        # ── 1. Load voter data from MySQL ─────────────────────────
        voter = _find_voter_by_epic(epic_no)
        if not voter:
            raise ValueError(f"Voter not found in MySQL: {epic_no}")

        # ── 2. Upload photo to Cloudinary ─────────────────────────
        photo_url = None
        if photo_path and os.path.exists(photo_path):
            upload_result = cloudinary.uploader.upload(
                photo_path,
                public_id  = epic_no,
                folder     = CLOUDINARY_PHOTO_FOLDER,
                overwrite  = True,
                quality    = "auto",
            )
            photo_url = upload_result.get("secure_url")

        # ── 3. Generate card image ────────────────────────────────
        card_path = generate_card(
            voter_data = voter,
            photo_path = photo_path,
            ptc_code   = ptc_code,
        )

        # ── 4. Upload card to Cloudinary ──────────────────────────
        card_result = cloudinary.uploader.upload(
            card_path,
            public_id  = epic_no,
            folder     = CLOUDINARY_CARDS_FOLDER,
            overwrite  = True,
            quality    = "auto",
        )
        card_url = card_result.get("secure_url")

        now = datetime.now(timezone.utc).isoformat()

        # ── 5. Save to MongoDB gen_voters_col ────────────────────
        gen_voters_col.update_one(
            {'epic_no': epic_no, 'mobile': mobile},
            {'$set': {
                **voter,
                'mobile':    mobile,
                'ptc_code':  ptc_code,
                'photo_url': photo_url,
                'card_url':  card_url,
                'generated_at': now,
                'referred_by_ptc': referred_by_ptc,
            },
             '$setOnInsert': {
                'referral_id': generate_serial_number(),
                'referred_members_count': 0,
             }
            },
            upsert=True,
        )

        # ── 6. Update stats in MongoDB stats_col ─────────────────
        stats_col.update_one(
            {'epic_no': epic_no},
            {'$inc': {'count': 1},
             '$set': {
                'last_generated': now,
                'photo_url':      photo_url,
                'card_url':       card_url,
                'auth_mobile':    mobile,
             }
            },
            upsert=True,
        )

        # ── 7. Update referral count in MongoDB ───────────────────
        if referred_by_ptc:
            gen_voters_col.update_one(
                {'ptc_code': referred_by_ptc},
                {'$inc': {'referred_members_count': 1}},
            )

        # Cleanup temp photo
        if photo_path and os.path.exists(photo_path):
            try:
                os.remove(photo_path)
            except Exception:
                pass

        return {
            'success':   True,
            'card_url':  card_url,
            'photo_url': photo_url,
            'ptc_code':  ptc_code,
        }

    except Exception as exc:
        raise self.retry(exc=exc)
