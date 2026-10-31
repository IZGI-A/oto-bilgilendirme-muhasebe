"""Arka planda çalışan gönderim işi.

Her kalemin durumu anında SQLite'a yazılır; program kapanırsa iş kaldığı yerden devam ettirilebilir.
"""
from __future__ import annotations

import json
import logging
import os
import smtplib
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import db, mailer, settings
from .preview import Preview

log = logging.getLogger(__name__)


@dataclass
class JobStatus:
    id: int
    durum: str
    mesaj: str
    baslangic: str
    bitis: str
    toplam: int
    gonderildi: int
    hata: int
    bekliyor: int

    @property
    def running(self) -> bool:
        return self.durum == "calisiyor"


def create_job(preview: Preview, selected_file_ids: set[str]) -> int | None:
    """Seçilen dosyalardan iş oluşturur. Seçili dosyası olan, mail adresi olan mükellefler dahil edilir."""
    kalemler = []
    for row in preview.rows:
        if row.mukellef is None or not row.recipients:
            continue
        files = [f.info for f in row.files if f.id in selected_file_ids]
        if not files:
            continue
        kalemler.append(
            (
                row.mukellef["id"],
                row.mukellef["firma_unvani"],
                "; ".join(row.recipients),
                json.dumps(
                    [{"yol": f.path, "ad": f.name, "boyut": f.size, "mtime": f.mtime} for f in files],
                    ensure_ascii=False,
                ),
            )
        )
    if not kalemler:
        return None
    with db.transaction() as conn:
        job_id = conn.execute(
            "INSERT INTO gonderim_isi (baslangic, bitis, durum) VALUES (?, ?, 'durduruldu')",
            (preview.start.isoformat(), preview.end.isoformat()),
        ).lastrowid
        conn.executemany(
            "INSERT INTO gonderim_kalem (is_id, mukellef_id, firma_unvani, alicilar, dosyalar) VALUES (?, ?, ?, ?, ?)",
            [(job_id, *k) for k in kalemler],
        )
    return job_id


def status(job_id: int) -> JobStatus | None:
    with db.connect() as conn:
        job = conn.execute("SELECT * FROM gonderim_isi WHERE id=?", (job_id,)).fetchone()
        if job is None:
            return None
        counts = dict(
            conn.execute(
                "SELECT durum, COUNT(*) FROM gonderim_kalem WHERE is_id=? GROUP BY durum", (job_id,)
            ).fetchall()
        )
    return JobStatus(
        id=job["id"],
        durum=job["durum"],
        mesaj=job["mesaj"],
        baslangic=job["baslangic"],
        bitis=job["bitis"],
        toplam=sum(counts.values()),
        gonderildi=counts.get("gonderildi", 0),
        hata=counts.get("hata", 0),
        bekliyor=counts.get("bekliyor", 0),
    )


def recover_interrupted() -> None:
    """Açılışta: program kapanırken 'çalışıyor' kalmış işleri 'durduruldu' yapar."""
    with db.connect() as conn:
        conn.execute(
            "UPDATE gonderim_isi SET durum='durduruldu', mesaj='Program kapandığı için yarım kaldı' "
            "WHERE durum='calisiyor'"
        )


def unfinished_jobs() -> list[JobStatus]:
    with db.connect() as conn:
        ids = [
            r[0]
            for r in conn.execute(
                "SELECT DISTINCT i.id FROM gonderim_isi i JOIN gonderim_kalem k ON k.is_id = i.id "
                "WHERE i.durum = 'durduruldu' AND k.durum = 'bekliyor' ORDER BY i.id DESC"
            )
        ]
    return [s for s in (status(i) for i in ids) if s]


def retry_failed(job_id: int) -> None:
    with db.connect() as conn:
        conn.execute("UPDATE gonderim_kalem SET durum='bekliyor', hata='' WHERE is_id=? AND durum='hata'", (job_id,))


def _set_job(job_id: int, durum: str, mesaj: str = "") -> None:
    with db.connect() as conn:
        conn.execute("UPDATE gonderim_isi SET durum=?, mesaj=? WHERE id=?", (durum, mesaj, job_id))


def _set_kalem(kalem_id: int, durum: str, hata: str = "") -> None:
    with db.connect() as conn:
        conn.execute(
            "UPDATE gonderim_kalem SET durum=?, hata=?, sent_at=CASE WHEN ?='gonderildi' "
            "THEN datetime('now', 'localtime') ELSE sent_at END WHERE id=?",
            (durum, hata, durum, kalem_id),
        )


class SkipKalem(Exception):
    """Sadece bu mükellefi etkileyen hata; iş devam eder."""


SessionFactory = Callable[[settings.Settings], "mailer.MailSession"]


class JobRunner:
    """Aynı anda tek gönderim işi çalıştırır."""

    def __init__(self, session_factory: SessionFactory = mailer.MailSession):
        self._session_factory = session_factory
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self.current_job: int | None = None

    def is_busy(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self, job_id: int) -> bool:
        with self._lock:
            if self.is_busy():
                return False
            self._stop.clear()
            self.current_job = job_id
            _set_job(job_id, "calisiyor")
            self._thread = threading.Thread(target=self._run, args=(job_id,), daemon=True)
            self._thread.start()
            return True

    def stop(self) -> None:
        self._stop.set()

    def wait(self, timeout: float | None = None) -> None:
        if self._thread:
            self._thread.join(timeout)

    def _run(self, job_id: int) -> None:
        cfg = settings.load()
        try:
            with self._session_factory(cfg) as session:
                with db.connect() as conn:
                    job = conn.execute("SELECT baslangic, bitis FROM gonderim_isi WHERE id=?", (job_id,)).fetchone()
                    period = {"baslangic": _tr_date(job["baslangic"]), "bitis": _tr_date(job["bitis"])}
                    kalemler = conn.execute(
                        "SELECT * FROM gonderim_kalem WHERE is_id=? AND durum='bekliyor' ORDER BY id", (job_id,)
                    ).fetchall()
                for i, kalem in enumerate(kalemler):
                    if self._stop.is_set():
                        _set_job(job_id, "durduruldu", "Kullanıcı tarafından durduruldu")
                        return
                    try:
                        self._send_kalem(session, cfg, kalem, period)
                        _set_kalem(kalem["id"], "gonderildi")
                    except SkipKalem as exc:
                        log.warning("Kalem %s gönderilemedi: %s", kalem["id"], exc)
                        _set_kalem(kalem["id"], "hata", str(exc))
                    if i < len(kalemler) - 1 and self._stop.wait(cfg.send_delay_sec):
                        _set_job(job_id, "durduruldu", "Kullanıcı tarafından durduruldu")
                        return
            _set_job(job_id, "tamamlandi")
        except (mailer.FatalSendError, mailer.MailConfigError) as exc:
            log.error("Gönderim işi %s durdu: %s", job_id, exc)
            _set_job(job_id, "durduruldu", str(exc))
        except OSError as exc:
            log.exception("Gönderim işi %s bağlantı hatasıyla durdu", job_id)
            _set_job(job_id, "durduruldu", f"Bağlantı hatası: {exc}")
        except Exception as exc:
            log.exception("Gönderim işi %s beklenmeyen hatayla durdu", job_id)
            _set_job(job_id, "durduruldu", f"Beklenmeyen hata: {exc}")
        finally:
            self.current_job = None

    def _send_kalem(self, session, cfg: settings.Settings, kalem, period: dict[str, str]) -> None:
        dosyalar = json.loads(kalem["dosyalar"])
        with db.connect() as conn:
            already = {r[0] for r in conn.execute("SELECT yol FROM gonderilen_dosya WHERE kalem_id=?", (kalem["id"],))}
        pending = [d for d in dosyalar if d["yol"] not in already]
        if not pending:
            return

        files: list[tuple[str, int, float]] = []
        for d in pending:
            try:
                st = os.stat(d["yol"])
            except OSError as exc:
                raise SkipKalem(f"Dosya bulunamadı: {d['ad']}") from exc
            files.append((d["yol"], st.st_size, st.st_mtime))

        try:
            groups = mailer.split_attachments(
                [(p, s) for p, s, _ in files], int(cfg.max_mail_mb * 1024 * 1024)
            )
        except ValueError as exc:
            raise SkipKalem(str(exc)) from exc

        info = {p: (s, m) for p, s, m in files}
        recipients = [a.strip() for a in kalem["alicilar"].split(";") if a.strip()]
        base_subject = mailer.render(cfg.subject_template, firma=kalem["firma_unvani"], **period)
        for n, group in enumerate(groups, start=1):
            subject = base_subject if len(groups) == 1 else f"{base_subject} ({n}/{len(groups)})"
            body = mailer.render(
                cfg.body_template,
                firma=kalem["firma_unvani"],
                dosya_listesi="\n".join(f"- {Path(p).name}" for p in group),
                **period,
            )
            try:
                msg = mailer.build_message(
                    cfg.sender_email, cfg.sender_name, recipients, subject, body, group
                )
            except OSError as exc:
                raise SkipKalem(f"Dosya okunamadı: {exc}") from exc
            try:
                session.send(msg)
            except smtplib.SMTPRecipientsRefused as exc:
                raise SkipKalem("Alıcı adresi reddedildi: " + ", ".join(exc.recipients)) from exc
            except smtplib.SMTPResponseException as exc:
                raise SkipKalem(f"Mail sunucusu hatası: {mailer._smtp_text(exc)}") from exc
            with db.connect() as conn:
                conn.executemany(
                    "INSERT INTO gonderilen_dosya (yol, boyut, mtime, mukellef_id, kalem_id) VALUES (?, ?, ?, ?, ?)",
                    [(p, info[p][0], info[p][1], kalem["mukellef_id"], kalem["id"]) for p in group],
                )


def _tr_date(iso: str) -> str:
    y, m, d = iso.split("-")
    return f"{d}.{m}.{y}"


runner = JobRunner()
