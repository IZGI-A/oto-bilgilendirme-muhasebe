"""SQLite bağlantısı ve şema. Tüm veritabanı erişimi bu modül üzerinden yapılır."""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from typing import Iterator

from . import settings

SCHEMA_V1 = """
CREATE TABLE mukellef (
    id            INTEGER PRIMARY KEY,
    firma_unvani  TEXT NOT NULL,
    firma_norm    TEXT NOT NULL,
    vergi_no      TEXT UNIQUE,
    tc_no         TEXT UNIQUE,
    sgk_sicil_no  TEXT,
    mail          TEXT NOT NULL DEFAULT '',
    aktif         INTEGER NOT NULL DEFAULT 1,
    created_at    TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    updated_at    TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    CHECK (vergi_no IS NOT NULL OR tc_no IS NOT NULL)
);
CREATE INDEX ix_mukellef_firma_norm ON mukellef(firma_norm);

CREATE TABLE klasor_eslesme (
    klasor_adi_norm TEXT PRIMARY KEY,
    klasor_adi      TEXT NOT NULL,
    mukellef_id     INTEGER NOT NULL REFERENCES mukellef(id) ON DELETE CASCADE
);

CREATE TABLE gonderim_isi (
    id          INTEGER PRIMARY KEY,
    baslangic   TEXT NOT NULL,
    bitis       TEXT NOT NULL,
    -- calisiyor | durduruldu | tamamlandi
    durum       TEXT NOT NULL,
    mesaj       TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE gonderim_kalem (
    id           INTEGER PRIMARY KEY,
    is_id        INTEGER NOT NULL REFERENCES gonderim_isi(id) ON DELETE CASCADE,
    mukellef_id  INTEGER REFERENCES mukellef(id) ON DELETE SET NULL,
    firma_unvani TEXT NOT NULL,
    alicilar     TEXT NOT NULL,
    -- JSON: [{"yol", "ad", "boyut", "mtime"}]
    dosyalar     TEXT NOT NULL,
    -- bekliyor | gonderildi | hata
    durum        TEXT NOT NULL DEFAULT 'bekliyor',
    hata         TEXT NOT NULL DEFAULT '',
    sent_at      TEXT
);
CREATE INDEX ix_kalem_is ON gonderim_kalem(is_id, durum);

CREATE TABLE gonderilen_dosya (
    id           INTEGER PRIMARY KEY,
    yol          TEXT NOT NULL,
    boyut        INTEGER NOT NULL,
    mtime        REAL NOT NULL,
    mukellef_id  INTEGER,
    kalem_id     INTEGER REFERENCES gonderim_kalem(id) ON DELETE SET NULL,
    sent_at      TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);
CREATE INDEX ix_gonderilen_imza ON gonderilen_dosya(yol, boyut, mtime);
"""

# SGK sicil no yerine telefon numarası tutulur; eski SGK değerleri silinir
MIGRATION_V2 = """
ALTER TABLE mukellef RENAME COLUMN sgk_sicil_no TO telefon;
UPDATE mukellef SET telefon = NULL;
"""

# Gönderim kanalı (mail | whatsapp). "Daha önce gönderildi" kontrolü kanal bazında yapılır:
# mail ile giden dosya WhatsApp'tan da gönderilebilir. Eski kayıtlar mail kabul edilir.
MIGRATION_V3 = """
ALTER TABLE gonderim_kalem ADD COLUMN kanal TEXT NOT NULL DEFAULT 'mail';
ALTER TABLE gonderilen_dosya ADD COLUMN kanal TEXT NOT NULL DEFAULT 'mail';
"""

# Her eleman bir sürüm yükseltmesi: MIGRATIONS[0] şemayı 0 -> 1'e taşır.
MIGRATIONS = [SCHEMA_V1, MIGRATION_V2, MIGRATION_V3]


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(settings.db_path(), timeout=10, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 10000")
    return conn


@contextmanager
def connect() -> Iterator[sqlite3.Connection]:
    """Kısa ömürlü bağlantı (autocommit). Toplu yazmalar için transaction() kullanın."""
    conn = _connect()
    try:
        yield conn
    finally:
        conn.close()


@contextmanager
def transaction() -> Iterator[sqlite3.Connection]:
    """Tek transaction: hata olursa hiçbir değişiklik yazılmaz."""
    conn = _connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        yield conn
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


def init() -> None:
    conn = _connect()
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        for i in range(version, len(MIGRATIONS)):
            conn.executescript("BEGIN;" + MIGRATIONS[i] + f"PRAGMA user_version = {i + 1}; COMMIT;")
    finally:
        conn.close()
