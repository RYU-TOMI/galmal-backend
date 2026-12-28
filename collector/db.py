# -*- coding: utf-8 -*-
"""SQLite 저장소. 표준 라이브러리만 사용."""
import sqlite3
from datetime import date, timedelta
from pathlib import Path

DB_PATH = Path(__file__).resolve().parent.parent / "data" / "prices.db"

KEEP_DAYS = 90                       # 통계가 보는 창은 30일이다. 나머지는 요일·출발월 표본용 여유
VACUUM_ABOVE = 50 * 1024 * 1024      # GitHub 파일 상한 100MiB 의 절반(50MiB 부터 push 경고가 뜬다)

SCHEMA = """
CREATE TABLE IF NOT EXISTS offers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    fetched_date TEXT NOT NULL,          -- 수집일 (YYYY-MM-DD)
    origin TEXT NOT NULL,
    destination TEXT NOT NULL,
    depart_date TEXT NOT NULL,
    return_date TEXT,
    price INTEGER NOT NULL,              -- KRW
    airline TEXT,
    transfers INTEGER,               -- 가는 편 경유 횟수
    return_transfers INTEGER,        -- 오는 편 경유 횟수
    link TEXT,
    UNIQUE(fetched_date, origin, destination, depart_date, return_date, airline, price)
);
CREATE INDEX IF NOT EXISTS idx_offers_route ON offers(origin, destination, fetched_date);

-- 공개 저장소에 커밋되는 DB이므로 메일 메타데이터만 저장 (본문은 emails_raw.db)
-- 🔴 `parsed` 가 **「이 메일을 처리했나」의 유일한 영속 기록**이다 (BB33, 2026-09-22).
--    예전엔 메일함의 `\Seen` 이 그 역할을 했는데, 그러면 파싱이 실패한 메일도 읽음이 되어
--    **다시는 안 온다** — 본문 DB(`emails_raw.db`)는 러너와 함께 사라지므로 재파싱도 불가능했다.
--    이 표시는 매일 커밋되는 공개 DB 에 있으므로 러너가 꺼져도 남는다.
CREATE TABLE IF NOT EXISTS emails (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    received_at TEXT,
    sender TEXT,
    subject TEXT,
    parsed INTEGER DEFAULT 0,        -- 0: 아직(다음 실행이 다시 가져온다) · 1: 파싱까지 끝남
    UNIQUE(received_at, sender, subject)
);

-- 발견 피드용 광역 최저가 (목적지당 1건, fetch_breadth.py). "어디 갈까" 엔진.
CREATE TABLE IF NOT EXISTS broad_offers (
    fetched_date TEXT NOT NULL,
    origin TEXT NOT NULL,
    destination TEXT NOT NULL,
    price INTEGER,
    transfers INTEGER,
    depart_date TEXT,
    return_date TEXT,
    found_at TEXT,
    PRIMARY KEY (fetched_date, origin, destination)
);
CREATE INDEX IF NOT EXISTS idx_broad_dest ON broad_offers(destination, fetched_date);

-- 구독 알림 발송 로그 (이메일은 해시로만 저장 — 공개 저장소에 PII 금지)
CREATE TABLE IF NOT EXISTS alert_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sent_date TEXT,
    email_hash TEXT,                 -- sha256 앞 16자
    origin TEXT,
    destination TEXT,
    depart_date TEXT,
    return_date TEXT,
    price INTEGER
);
CREATE INDEX IF NOT EXISTS idx_alert_log ON alert_log(email_hash, origin, destination);

-- 프로모션 메일에서 LLM으로 추출한 구조화 특가 정보 (공개 가능: 요약+공식 링크만)
CREATE TABLE IF NOT EXISTS mail_deals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    received_at TEXT,
    airline TEXT,
    origin TEXT,                     -- 출발 도시 (없으면 NULL)
    destination TEXT,                -- 도착 도시 (없으면 NULL)
    price_krw INTEGER,               -- 광고된 편도/최저가 (없으면 NULL)
    promo_end TEXT,                  -- 판매 종료일 YYYY-MM-DD (없으면 NULL)
    summary TEXT NOT NULL,           -- 한 줄 요약
    url TEXT,                        -- 항공사 공식 프로모션 페이지 (개인화 링크 금지)
    UNIQUE(received_at, airline, destination, summary)
);
"""

RAW_SCHEMA = """
CREATE TABLE IF NOT EXISTS emails_raw (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    received_at TEXT,
    sender TEXT,
    subject TEXT,
    body_html TEXT,
    processed INTEGER DEFAULT 0,
    UNIQUE(received_at, sender, subject)
);
"""


def connect():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    # 구버전 emails 테이블(본문 포함)은 공개 커밋 대상이므로 메타데이터 전용으로 재생성
    cols = [c[1] for c in conn.execute("PRAGMA table_info(emails)")]
    if "body_html" in cols:
        conn.execute("DROP TABLE emails")
    conn.executescript(SCHEMA)
    try:
        conn.execute("ALTER TABLE offers ADD COLUMN return_transfers INTEGER")
    except sqlite3.OperationalError:
        pass  # 이미 존재
    try:
        conn.execute("ALTER TABLE emails ADD COLUMN parsed INTEGER DEFAULT 0")
        # 🔴 **컬럼을 방금 만들었다 = 기존 행은 옛 경로로 이미 처리된 메일들이다** (BB33).
        #    그대로 0으로 두면 다음 수집이 그 전부를 다시 받아 **LLM 을 또 호출한다**(상한 때문에
        #    며칠에 걸쳐, 그 동안 「상한 초과」 헛경보까지 뜬다). 한 번만 도는 자리라 여기서 정리한다.
        conn.execute("UPDATE emails SET parsed=1")
    except sqlite3.OperationalError:
        pass  # 이미 존재 — 그때는 건드리지 않는다(새 메일의 0 을 1 로 만들면 안 된다)
    return conn


def prune(conn):
    """`offers` 를 GitHub 파일 상한(100MiB) 아래로 유지한다 (BB3 · BE30).

    2026-11-10 부터 `prices.db` 가 100MiB 를 넘어 push 가 매일 거부됐다. 70% 가 예약 링크였는데
    링크는 **최신 수집일 것만** 읽힌다(`detect_deals`).

    🔴 기준일은 오늘이 아니라 **최신 수집일**이다 — 수집이 오래 멈췄다 돌아와도 이력을 통째로 지우지 않는다.
    `VACUUM` 없이는 파일이 안 줄어든다. 매번 하면 git 델타가 커져서 상한의 절반을 넘을 때만 한다.
    """
    latest = conn.execute("SELECT MAX(fetched_date) FROM offers").fetchone()[0]
    if latest is None:
        return
    oldest = (date.fromisoformat(latest) - timedelta(days=KEEP_DAYS)).isoformat()
    conn.execute("DELETE FROM offers WHERE fetched_date<?", (oldest,))
    conn.execute("UPDATE offers SET link='' WHERE fetched_date<? AND link<>''", (latest,))
    conn.commit()
    size = (conn.execute("PRAGMA page_count").fetchone()[0]
            * conn.execute("PRAGMA page_size").fetchone()[0])
    if size > VACUUM_ABOVE:
        conn.execute("VACUUM")


def connect_raw():
    """메일 본문 보관용 로컬 전용 DB (git 제외)."""
    raw_path = DB_PATH.parent / "emails_raw.db"
    raw_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(raw_path)
    conn.executescript(RAW_SCHEMA)
    return conn
