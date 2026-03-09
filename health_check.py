"""
Health Check and Monitoring Endpoints
======================================
HYBRID: MySQL (voters) + MongoDB (generated_voters, stats, OTP, etc.)
"""
from flask import jsonify, Blueprint
from datetime import datetime, timezone
import sys
import os

health_bp = Blueprint('health', __name__)


def check_mysql_connection(engine, db_name: str) -> dict:
    """Check MySQL connection health — voters table."""
    try:
        from sqlalchemy import text
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
            row = conn.execute(text(
                "SELECT ROUND(SUM(data_length + index_length) / 1024 / 1024, 2), COUNT(*) "
                "FROM information_schema.tables WHERE table_schema = :db"
            ), {"db": db_name}).fetchone()
        return {
            'status':   'healthy',
            'database': db_name,
            'tables':   int(row[1] or 0),
            'size_mb':  float(row[0] or 0),
        }
    except Exception as e:
        return {'status': 'unhealthy', 'database': db_name, 'error': str(e)}


def check_mongodb_connection(client, db_name: str) -> dict:
    """Check MongoDB connection health — generated voters DB."""
    try:
        client.admin.command('ping')
        db = client[db_name]
        stats = db.command('dbstats')
        return {
            'status':       'healthy',
            'database':     db_name,
            'collections':  stats.get('collections', 0),
            'size_mb':      round(stats.get('dataSize', 0) / (1024 * 1024), 2),
        }
    except Exception as e:
        return {'status': 'unhealthy', 'database': db_name, 'error': str(e)}


def check_redis_connection(redis_client) -> dict:
    """Check Redis connection health."""
    if not redis_client:
        return {'status': 'disabled', 'message': 'Redis not configured'}
    try:
        redis_client.ping()
        info = redis_client.info('memory')
        return {
            'status':            'healthy',
            'used_memory_mb':    round(info.get('used_memory', 0) / (1024 * 1024), 2),
            'connected_clients': redis_client.info('clients').get('connected_clients', 0),
        }
    except Exception as e:
        return {'status': 'unhealthy', 'error': str(e)}


def check_cloudinary_connection() -> dict:
    """Check Cloudinary API health."""
    try:
        import cloudinary.api
        usage = cloudinary.api.usage()
        return {
            'status':       'healthy',
            'credits_used': usage.get('credits', {}).get('usage', 0),
            'plan':         usage.get('plan', 'unknown'),
        }
    except Exception as e:
        return {'status': 'unhealthy', 'error': str(e)}


@health_bp.route('/health')
def health_check():
    """Basic health check — returns 200 if app is running."""
    return jsonify({
        'status':    'healthy',
        'timestamp': datetime.now(timezone.utc).isoformat(),
        'service':   'voter-id-generator',
        'version':   '4.0',
    })


@health_bp.route('/health/ready')
def readiness_check():
    """
    Readiness check — returns 200 if app is ready to serve traffic.
    Checks MySQL (voters) + MongoDB (generated) + Cloudinary.
    """
    from app import engine, gen_mongo_client, _redis_client
    import config

    MYSQL_DB = os.getenv("MYSQL_DB", "voter_id_generator")

    checks = {
        'mysql_voters':      check_mysql_connection(engine, MYSQL_DB),
        'mongodb_generated': check_mongodb_connection(gen_mongo_client, config.GEN_MONGO_DB_NAME),
        'redis':             check_redis_connection(_redis_client),
        'cloudinary':        check_cloudinary_connection(),
    }

    all_healthy = all(
        checks[svc]['status'] == 'healthy'
        for svc in ['mysql_voters', 'mongodb_generated', 'cloudinary']
    )
    status_code = 200 if all_healthy else 503

    return jsonify({
        'status':    'ready' if all_healthy else 'not_ready',
        'timestamp': datetime.now(timezone.utc).isoformat(),
        'checks':    checks,
    }), status_code


@health_bp.route('/health/live')
def liveness_check():
    """Liveness check — returns 200 if app process is alive."""
    return jsonify({
        'status':         'alive',
        'timestamp':      datetime.now(timezone.utc).isoformat(),
        'python_version': sys.version,
        'uptime_seconds': 0,
    })


@health_bp.route('/health/metrics')
def metrics():
    """Basic metrics — key performance indicators."""
    from app import engine, SessionLocal, Voter, gen_voters_col, stats_col, rate_limiter
    from sqlalchemy import func

    db = SessionLocal()
    try:
        metrics_data = {
            'timestamp': datetime.now(timezone.utc).isoformat(),
            'database': {
                'total_voters':    db.query(func.count(Voter.id)).scalar() or 0,
                'total_generated': gen_voters_col.estimated_document_count(),
                'total_stats':     stats_col.estimated_document_count(),
            },
            'rate_limiter': {
                'active_keys': len(rate_limiter.requests),
            },
        }
        return jsonify(metrics_data)
    except Exception as e:
        return jsonify({'error': 'Failed to collect metrics', 'message': str(e)}), 500
    finally:
        db.close()
