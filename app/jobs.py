"""Arka planda çalışan gönderim işi.

Her kalemin durumu anında SQLite'a yazılır; program kapanırsa iş kaldığı yerden devam ettirilebilir.
"""
from __future__ import annotations

import json
import logging
import os
import smtplib
import threading
from contextlib import ExitStack
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import db, mailer, settings, whatsapp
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
    kanallar: list[str] = field(default_factory=list)

    @property
    def running(self) -> bool:
        return self.durum == "calisiyor"


def create_job(
    preview: Preview, selected_file_ids: set[str], kanallar: dict[int, set[str]] | None = None
) -> int | None:
    """Seçilen dosyalardan iş oluşturur: her mükellef ve seçilen her kanal için bir kalem.

    kanallar: mükellef id -> seçilen kanallar (verilmezse önizlemedeki varsayılanlar).
    Bir dosya, seçilen kanallardan sadece daha önce gönderilmediklerine gider. Tüm seçili
    kanallardan zaten gönderilmişse (kullanıcı bilerek işaretlemiş) hepsine tekrar gider.
    """
    kalemler = []
    for row in preview.rows:
        if row.mukellef is None:
            continue
        mid = row.mukellef["id"]
        wanted = kanallar.get(mid, set()) if kanallar is not None else set(row.default_kanallar)
        chosen = [k for k in row.available_kanallar if k in wanted]
        files = [f for f in row.files if f.id in selected_file_ids]
        if not chosen or not files:
            continue
        per_kanal: dict[str, list] = {k: [] for k in chosen}
        for f in files:
            targets = [k for k in chosen if k not in f.sent] or chosen
            for k in targets:
                per_kanal[k].append(f.info)
        for kanal in chosen:
            infos = per_kanal[kanal]
            if not infos:
                continue
            kalemler.append(
                (
                    kanal,
                    mid,
                    row.mukellef["firma_unvani"],
                    "; ".join(row.recipients_for(kanal)),
                    json.dumps(
                        [{"yol": f.path, "ad": f.name, "boyut": f.size, "mtime": f.mtime} for f in infos],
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
            "INSERT INTO gonderim_kalem (is_id, kanal, mukellef_id, firma_unvani, alicilar, dosyalar) "
            "VALUES (?, ?, ?, ?, ?, ?)",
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
        kanallar = [
            r[0] for r in conn.execute("SELECT DISTINCT kanal FROM gonderim_kalem WHERE is_id=? ORDER BY kanal", (job_id,))
        ]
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
        kanallar=kanallar,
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


_KANAL_ADI = {"mail": "Mail", "whatsapp": "WhatsApp"}


class SkipKalem(Exception):
    """Sadece bu mükellefi etkileyen hata; iş devam eder."""


SessionFactory = Callable[[settings.Settings], object]


class JobRunner:
    """Aynı anda tek gönderim işi çalıştırır."""

    def __init__(
        self,
        session_factory: SessionFactory = mailer.MailSession,
        whatsapp_factory: SessionFactory = whatsapp.WhatsAppSession,
    ):
        self._factories = {"mail": session_factory, "whatsapp": whatsapp_factory}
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
        # Bir kanalda gönderimi durduran hata (giriş, limit, ayar eksik) diğer kanalı etkilemez:
        # o kanalın kalan kalemleri "bekliyor" kalır, diğer kanal devam eder.
        stopped: dict[str, str] = {}
        try:
            with ExitStack() as stack:
                sessions: dict[str, object] = {}

                def session_for(kanal: str):
                    # Bağlantı ilk gerektiğinde açılır: sadece WhatsApp gönderilecekse mail sunucusuna bağlanılmaz
                    if kanal not in sessions:
                        sessions[kanal] = stack.enter_context(self._factories[kanal](cfg))
                    return sessions[kanal]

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
                    kanal = kalem["kanal"]
                    if kanal in stopped:
                        continue
                    try:
                        self._send_kalem(session_for(kanal), cfg, kalem, period)
                        _set_kalem(kalem["id"], "gonderildi")
                    except SkipKalem as exc:
                        log.warning("Kalem %s gönderilemedi: %s", kalem["id"], exc)
                        _set_kalem(kalem["id"], "hata", str(exc))
                    except (mailer.FatalSendError, mailer.MailConfigError) as exc:
                        log.error("Gönderim işi %s, %s kanalı durdu: %s", job_id, kanal, exc)
                        stopped[kanal] = str(exc)
                        continue
                    except OSError as exc:
                        log.exception("Gönderim işi %s, %s kanalı bağlantı hatasıyla durdu", job_id, kanal)
                        stopped[kanal] = f"Bağlantı hatası: {exc}"
                        continue
                    if i < len(kalemler) - 1 and self._stop.wait(cfg.send_delay_sec):
                        _set_job(job_id, "durduruldu", "Kullanıcı tarafından durduruldu")
                        return
            if stopped:
                many = len(stopped) > 1 or len({k["kanal"] for k in kalemler}) > 1
                _set_job(
                    job_id,
                    "durduruldu",
                    " ".join(
                        (f"{_KANAL_ADI.get(k, k)}: {m}" if many else m) for k, m in stopped.items()
                    ),
                )
            else:
                _set_job(job_id, "tamamlandi")
        except Exception as exc:
            log.exception("Gönderim işi %s beklenmeyen hatayla durdu", job_id)
            _set_job(job_id, "durduruldu", f"Beklenmeyen hata: {exc}")
        finally:
            self.current_job = None

    def _send_kalem(self, session, cfg: settings.Settings, kalem, period: dict[str, str]) -> None:
        files = _pending_files(kalem)
        if not files:
            return
        if kalem["kanal"] == "whatsapp":
            self._send_whatsapp(session, cfg, kalem, period, files)
        else:
            self._send_mail(session, cfg, kalem, period, files)

    def _send_mail(self, session, cfg, kalem, period: dict[str, str], files: list[tuple[str, int, float]]) -> None:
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
            body, html_body = mailer.render_body(
                cfg, kalem["firma_unvani"], [Path(p).name for p in group], **period
            )
            try:
                msg = mailer.build_message(
                    cfg.sender_email, cfg.sender_name, recipients, subject, body, group, html_body
                )
            except OSError as exc:
                raise SkipKalem(f"Dosya okunamadı: {exc}") from exc
            try:
                session.send(msg)
            except smtplib.SMTPRecipientsRefused as exc:
                raise SkipKalem("Alıcı adresi reddedildi: " + ", ".join(exc.recipients)) from exc
            except smtplib.SMTPResponseException as exc:
                raise SkipKalem(f"Mail sunucusu hatası: {mailer._smtp_text(exc)}") from exc
            _mark_sent(kalem, [(p, *info[p]) for p in group])

    def _send_whatsapp(self, session, cfg, kalem, period: dict[str, str], files: list[tuple[str, int, float]]) -> None:
        """Her dosya tek mesajda gider; mükellefin her numarasına ayrı ayrı."""
        recipients = [a.strip() for a in kalem["alicilar"].split(";") if a.strip()]
        errors: list[str] = []
        for path, size, mtime in files:
            name = Path(path).name
            mime = whatsapp.document_type(name)
            if mime is None:
                raise SkipKalem(f"{name}: bu dosya türü WhatsApp ile belge olarak gönderilemiyor")
            if size > whatsapp.MAX_DOCUMENT_BYTES:
                raise SkipKalem(f"{name} WhatsApp ile gönderilemeyecek kadar büyük (en fazla 100 MB)")
            try:
                with open(path, "rb") as fh:
                    content = fh.read()
            except OSError as exc:
                raise SkipKalem(f"Dosya okunamadı: {exc}") from exc
            try:
                media_id = session.upload(name, content, mime)
            except whatsapp.SendError as exc:
                raise SkipKalem(f"{name} yüklenemedi: {exc}") from exc
            params = whatsapp.template_params(cfg, firma=kalem["firma_unvani"], dosya_adi=name, **period)
            failed = False
            for to in recipients:
                try:
                    session.send_document(to, media_id, name, params)
                except whatsapp.SendError as exc:
                    failed = True
                    text = f"{whatsapp.display_phone(to)}: {exc}"
                    if text not in errors:
                        errors.append(text)
            # Bir numaraya bile gitmediyse dosya gönderilmemiş sayılır; tekrar denemede yeniden gider
            if not failed:
                _mark_sent(kalem, [(path, size, mtime)])
        if errors:
            raise SkipKalem("WhatsApp mesajı gönderilemedi: " + "; ".join(errors))


def _pending_files(kalem) -> list[tuple[str, int, float]]:
    """Kalemin henüz gönderilmemiş dosyaları: (yol, boyut, mtime). Kayıp dosya varsa SkipKalem."""
    dosyalar = json.loads(kalem["dosyalar"])
    with db.connect() as conn:
        already = {r[0] for r in conn.execute("SELECT yol FROM gonderilen_dosya WHERE kalem_id=?", (kalem["id"],))}
    files: list[tuple[str, int, float]] = []
    for d in dosyalar:
        if d["yol"] in already:
            continue
        try:
            st = os.stat(d["yol"])
        except OSError as exc:
            raise SkipKalem(f"Dosya bulunamadı: {d['ad']}") from exc
        files.append((d["yol"], st.st_size, st.st_mtime))
    return files


def _mark_sent(kalem, files: list[tuple[str, int, float]]) -> None:
    with db.connect() as conn:
        conn.executemany(
            "INSERT INTO gonderilen_dosya (yol, boyut, mtime, mukellef_id, kalem_id, kanal) VALUES (?, ?, ?, ?, ?, ?)",
            [(p, s, m, kalem["mukellef_id"], kalem["id"], kalem["kanal"]) for p, s, m in files],
        )


def _tr_date(iso: str) -> str:
    y, m, d = iso.split("-")
    return f"{d}.{m}.{y}"


runner = JobRunner()
