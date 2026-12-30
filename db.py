import json, sqlite3, time
from pathlib import Path
from contextlib import contextmanager

DATA_DIR = Path(__file__).resolve().parent / "data"
DATA_DIR.mkdir(exist_ok=True)
DB_PATH = DATA_DIR / "zhorp.sqlite3"

@contextmanager
def conn():
    c=sqlite3.connect(DB_PATH, timeout=30)
    c.row_factory=sqlite3.Row
    try:
        c.execute("PRAGMA journal_mode=WAL")
        yield c
        c.commit()
    finally: c.close()

def init_db():
    with conn() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS candles (
            open_time INTEGER PRIMARY KEY, open REAL, high REAL, low REAL, close REAL,
            volume REAL, close_time INTEGER, quote_volume REAL, taker_buy_base REAL
        )""")
        c.execute("""CREATE TABLE IF NOT EXISTS predictions (
            id INTEGER PRIMARY KEY AUTOINCREMENT, created_at REAL, market_start INTEGER,
            market_end INTEGER, asof_time INTEGER, elapsed_minute REAL, direction TEXT,
            p_up REAL, confidence REAL, strong INTEGER, model_version TEXT, market_slug TEXT,
            features TEXT, actual_outcome TEXT, outcome_source TEXT
        )""")
        c.execute("CREATE INDEX IF NOT EXISTS idx_pred_created ON predictions(created_at DESC)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_pred_market ON predictions(market_start)")
        c.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)")

def upsert_candle(row):
    with conn() as c:
        c.execute("INSERT OR REPLACE INTO candles VALUES (?,?,?,?,?,?,?,?,?)", tuple(row[:9]))

def bulk_upsert(rows):
    with conn() as c:
        c.executemany("INSERT OR REPLACE INTO candles VALUES (?,?,?,?,?,?,?,?,?)", rows)

def get_candles(limit=None):
    with conn() as c:
        if limit:
            rows=c.execute("SELECT * FROM (SELECT * FROM candles ORDER BY open_time DESC LIMIT ?) ORDER BY open_time",(limit,)).fetchall()
        else: rows=c.execute("SELECT * FROM candles ORDER BY open_time").fetchall()
    return [tuple(r) for r in rows]

def candle_count():
    with conn() as c: return int(c.execute("SELECT COUNT(*) FROM candles").fetchone()[0])

def save_model(model_dict, metrics):
    with conn() as c:
        c.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('model',?)",(json.dumps(model_dict),))
        c.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('metrics',?)",(json.dumps(metrics),))

def load_model():
    with conn() as c:
        row=c.execute("SELECT value FROM settings WHERE key='model'").fetchone()
    return json.loads(row[0]) if row else None

def load_metrics():
    with conn() as c:
        row=c.execute("SELECT value FROM settings WHERE key='metrics'").fetchone()
    return json.loads(row[0]) if row else None

def log_prediction(p):
    with conn() as c:
        c.execute("""INSERT INTO predictions(created_at,market_start,market_end,asof_time,elapsed_minute,direction,p_up,confidence,strong,model_version,market_slug,features)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",(p['created_at'],p['market_start'],p['market_end'],p['asof_time'],p['elapsed_minute'],p['direction'],p['p_up'],p['confidence'],int(p['strong']),p['model_version'],p.get('market_slug'),json.dumps(p.get('features',{}))))

def recent_predictions(limit=30):
    with conn() as c: rows=c.execute("SELECT * FROM predictions ORDER BY id DESC LIMIT ?",(limit,)).fetchall()
    return [dict(r) for r in rows]

def prediction_stats():
    with conn() as c:
        total=c.execute("SELECT COUNT(*) FROM predictions").fetchone()[0]
        strong=c.execute("SELECT COUNT(*) FROM predictions WHERE strong=1").fetchone()[0]
        resolved=c.execute("SELECT COUNT(*) FROM predictions WHERE actual_outcome IS NOT NULL AND direction IN ('UP','DOWN')").fetchone()[0]
        correct=c.execute("SELECT COUNT(*) FROM predictions WHERE actual_outcome=direction AND direction IN ('UP','DOWN')").fetchone()[0]
        strong_resolved=c.execute("SELECT COUNT(*) FROM predictions WHERE actual_outcome IS NOT NULL AND strong=1").fetchone()[0]
        strong_correct=c.execute("SELECT COUNT(*) FROM predictions WHERE actual_outcome=direction AND strong=1").fetchone()[0]
    return {"logged_predictions":int(total),"strong_predictions":int(strong),"resolved_predictions":int(resolved),"resolved_correct":int(correct),"resolved_accuracy":(correct/resolved if resolved else None),"resolved_strong_predictions":int(strong_resolved),"resolved_strong_correct":int(strong_correct),"resolved_strong_accuracy":(strong_correct/strong_resolved if strong_resolved else None)}

def mark_outcome(market_start, outcome, source):
    with conn() as c:
        c.execute("UPDATE predictions SET actual_outcome=?,outcome_source=? WHERE market_start=?",(outcome,source,market_start))
