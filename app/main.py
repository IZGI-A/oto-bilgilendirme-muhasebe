"""Web arayüzü. Sadece 127.0.0.1 üzerinde çalışır; tarayıcı otomatik açılır."""
from __future__ import annotations

import argparse
import html
import json
import logging
import mimetypes
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from contextlib import asynccontextmanager
from datetime import date, datetime
from logging.handlers import RotatingFileHandler
from urllib.parse import quote, urlsplit

from fastapi import FastAPI, Form, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import __version__, db, excel_io, jobs, mailer, mukellef_repo, oauth, preview, richtext, scanner, settings, whatsapp
from .matcher import Matcher
from .mukellef_repo import MukellefInput, ValidationError

HOST = "127.0.0.1"
# *.localhost tarayıcılarda (Chrome, Edge, Firefox) ayar gerektirmeden 127.0.0.1'e çözülür.
# Tarayıcı yeni adla açılır; eski ad (yer imleri bozulmasın diye) de kabul edilir.
HOSTNAME = "musavirpostasi.localhost"
LEGACY_HOSTNAME = "tahakkukmail.localhost"
# 80 doluysa veya yetki yoksa (macOS) 8765'e düşülür
PORTS = (80, 8765)
PING_PATH = "/_tahakkukmail"
APP_ID = "tahakkukmail"
# Yeni sürüm açılırken çalışan eski kopyayla konuşmak için (0.3.0 ve sonrası)
VERSION_PATH = PING_PATH + "/surum"
SHUTDOWN_PATH = PING_PATH + "/kapat"
# Tarayıcıdan gelen sahte form gönderileri bu başlığı ekleyemez
SHUTDOWN_HEADER = "X-Musavir-Postasi"
# Tarayıcıdaki başka sitelerin bu yerel uygulamaya istek atmasını (CSRF, DNS rebinding) engellemek için
ALLOWED_HOSTS = {"127.0.0.1", "localhost", HOSTNAME, LEGACY_HOSTNAME}
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
log = logging.getLogger("tahakkuk")


@asynccontextmanager
async def lifespan(_: FastAPI):
    db.init()
    jobs.recover_interrupted()
    yield


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


def _hostname(host: str) -> str:
    return host.rsplit(":", 1)[0].lower() if host.count(":") <= 1 else ""


@app.middleware("http")
async def local_only(request: Request, call_next):
    host = request.headers.get("host", "")
    # DNS rebinding: saldırganın alan adı 127.0.0.1'e yönlendirilse bile Host başlığı onun adını taşır
    if _hostname(host) not in ALLOWED_HOSTS:
        return PlainTextResponse("Geçersiz adres", status_code=400)
    if request.method not in SAFE_METHODS:
        # CSRF: başka bir siteden gönderilen formlar Origin (veya Sec-Fetch-Site) ile tanınır.
        # Tarayıcı dışı istemciler bu başlıkları göndermez; onlar zaten bu bilgisayarda çalışır.
        origin = request.headers.get("origin")
        if origin is not None:
            parts = urlsplit(origin)
            if parts.hostname not in ALLOWED_HOSTS or parts.netloc.lower() != host.lower():
                return PlainTextResponse("Başka bir siteden gelen istek reddedildi", status_code=403)
        elif request.headers.get("sec-fetch-site") not in (None, "same-origin", "none"):
            return PlainTextResponse("Başka bir siteden gelen istek reddedildi", status_code=403)
    return await call_next(request)


app.mount("/static", StaticFiles(directory=settings.resource_dir() / "static"), name="static")
templates = Jinja2Templates(directory=settings.resource_dir() / "templates")


def _filesize(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return str(n)


def _ts(value: float) -> str:
    return datetime.fromtimestamp(value).strftime("%d.%m.%Y %H:%M")


def _trdate(value) -> str:
    if not value:
        return ""
    if isinstance(value, date):
        return value.strftime("%d.%m.%Y")
    text = str(value)
    try:
        if len(text) == 10:
            return datetime.strptime(text, "%Y-%m-%d").strftime("%d.%m.%Y")
        return datetime.strptime(text, "%Y-%m-%d %H:%M:%S").strftime("%d.%m.%Y %H:%M")
    except ValueError:
        return text


def _static(name: str) -> str:
    """Statik dosya adresi; dosya değişince adres de değişir, tarayıcı eski sürümü önbellekten kullanmaz."""
    try:
        stamp = int(os.stat(settings.resource_dir() / "static" / name).st_mtime)
    except OSError:
        stamp = 0
    return f"/static/{name}?v={__version__}-{stamp}"


KANAL_LABELS = {"mail": "Mail", "whatsapp": "WhatsApp"}

# Üst menüdeki mail hesabı durumu ve eşleşmeyen klasör sayısı. Klasör taraması ağ diskinde
# yavaş olabileceği için sonuç bir süre saklanır; eşleşme, mükellef veya ayar değişince yenilenir.
HEADER_TTL = 300
_header_cache: dict = {"key": None, "at": 0.0, "data": None}
_header_lock = threading.Lock()


def _compute_header_info() -> dict:
    cfg = settings.load()
    if cfg.mail_mode == "hotmail":
        mail_ok = bool(cfg.sender_email and cfg.azure_client_id) and oauth.is_connected(cfg.azure_client_id, cfg.sender_email)
    else:
        mail_ok = bool(cfg.sender_email) and mailer.has_smtp_password(cfg)
    unmatched = 0
    if cfg.zirvedata_path:
        try:
            folders = scanner.list_person_folders(cfg.zirvedata_path)
            matcher = Matcher(mukellef_repo.for_matching(), mukellef_repo.manual_matches())
            unmatched = sum(1 for e in folders if matcher.match(e.name)[0] is None)
        except scanner.ScanError:
            unmatched = 0
    return {"email": cfg.sender_email, "mail_ok": mail_ok, "unmatched": unmatched}


def header_info() -> dict:
    key = str(settings.data_dir())
    with _header_lock:
        cached = _header_cache["data"]
        if cached is not None and _header_cache["key"] == key and time.monotonic() - _header_cache["at"] < HEADER_TTL:
            return cached
    try:
        data = _compute_header_info()
    except Exception:
        log.exception("Üst menü bilgisi alınamadı")
        data = {"email": "", "mail_ok": False, "unmatched": 0}
    with _header_lock:
        _header_cache.update(key=key, at=time.monotonic(), data=data)
    return data


def invalidate_header() -> None:
    # Zamanı 0'a çekmek yetmez: Windows'ta time.monotonic() bilgisayarın açık kalma süresidir,
    # açılıştan sonraki ilk dakikalarda HEADER_TTL'den küçük olur ve eski bilgi geçerli sayılırdı
    with _header_lock:
        _header_cache["data"] = None


templates.env.filters.update(filesize=_filesize, ts=_ts, trdate=_trdate, phone=whatsapp.display_phone)
templates.env.globals.update(kanal_labels=KANAL_LABELS, header_info=header_info)
templates.env.globals.update(version=__version__, static=_static)

# Excel içe aktarma önizlemeleri (onaylanana kadar bellekte)
_import_previews: dict[str, excel_io.ImportPreview] = {}
_import_lock = threading.Lock()


def render(request: Request, name: str, **ctx) -> HTMLResponse:
    return templates.TemplateResponse(request, name, ctx)


@app.get(PING_PATH, include_in_schema=False)
def ping():
    """Programın zaten çalışıp çalışmadığını anlamak için (porttaki başka bir programla karışmasın)."""
    return Response(APP_ID, media_type="text/plain")


@app.get(VERSION_PATH, include_in_schema=False)
def running_version():
    return Response(__version__, media_type="text/plain")


# uvicorn sunucusu (main() kurar); kapatma isteğinde durdurulur
_server = None


@app.post(SHUTDOWN_PATH, include_in_schema=False)
def shutdown(request: Request):
    """Yeni sürüm açılırken eski kopyayı kapatır. Devam eden gönderim önce durdurulur;
    kalan kalemler "bekliyor" olarak kalır ve yeni sürümde "Devam et" ile sürer."""
    if request.headers.get(SHUTDOWN_HEADER) != "kapat":
        return PlainTextResponse("Geçersiz istek", status_code=400)
    log.info("Kapatma isteği alındı (yeni sürüm açılıyor)")

    def stop() -> None:
        jobs.runner.stop()
        jobs.runner.wait(15)
        if _server is not None:
            _server.should_exit = True

    threading.Thread(target=stop, daemon=True).start()
    return PlainTextResponse("kapaniyor")


# --- Gönderim ---


@app.get("/", response_class=HTMLResponse)
def gonderim_page(request: Request):
    today = date.today()
    # Başka sekmeye gidip dönülünce son tarama kaybolmasın
    pv = preview.store.latest()
    if pv is not None:
        preview.refresh_sent(pv)
    return render(
        request,
        "gonderim.html",
        active="gonderim",
        pv=pv,
        start=(pv.start if pv else today.replace(day=1)).isoformat(),
        end=(pv.end if pv else today).isoformat(),
        unfinished=jobs.unfinished_jobs(),
        current_job=jobs.runner.current_job,
        cfg=settings.load(),
    )


@app.post("/tara", response_class=HTMLResponse)
def tara(request: Request, baslangic: date = Form(...), bitis: date = Form(...)):
    cfg = settings.load()
    try:
        pv = preview.build(cfg.zirvedata_path, baslangic, bitis, cfg.tahakkuk_paths, cfg.whatsapp_enabled)
    except scanner.ScanError as exc:
        return render(request, "partials/error.html", message=str(exc))
    preview.store.put(pv)
    log.info("Tarama: %s klasör, %s satır, %.2f sn", pv.folder_count, len(pv.rows), pv.seconds)
    return render(request, "partials/preview.html", pv=pv)


# Tarayıcının kendi içinde göstermesi güvenli olan türler; diğerleri indirilir
# (ör. klasördeki bir .html dosyası bu uygulamanın adresinde çalışmasın)
_INLINE_TYPES = {"application/pdf", "text/plain", "image/png", "image/jpeg", "image/gif", "image/webp", "image/bmp"}


@app.get("/dosya/{preview_id}/{file_id}")
def dosya_goster(preview_id: str, file_id: str):
    """Önizlemedeki bir dosyayı gösterir. Sadece taramada bulunan dosyalar açılabilir (yol istemciden alınmaz)."""
    pv = preview.store.get(preview_id)
    entry = pv.files_by_id().get(file_id) if pv else None
    if entry is None:
        return PlainTextResponse("Önizlemenin süresi doldu, lütfen tekrar tarayın.", status_code=404)
    info = entry[1].info
    if not os.path.isfile(info.path):
        return PlainTextResponse(f"Dosya bulunamadı: {info.name}", status_code=404)
    ctype = mimetypes.guess_type(info.name)[0] or "application/octet-stream"
    inline = ctype in _INLINE_TYPES
    return FileResponse(
        info.path,
        media_type=ctype if inline else "application/octet-stream",
        filename=info.name,
        content_disposition_type="inline" if inline else "attachment",
        headers={"X-Content-Type-Options": "nosniff"},
    )


@app.post("/gonder", response_class=HTMLResponse)
def gonder(
    request: Request,
    preview_id: str = Form(...),
    dosya: list[str] = Form(default=[]),
    kanal: list[str] = Form(default=[]),
):
    pv = preview.store.get(preview_id)
    if pv is None:
        return render(request, "partials/error.html", message="Önizlemenin süresi doldu, lütfen tekrar tarayın.")
    if jobs.runner.is_busy():
        return render(request, "partials/error.html", message="Devam eden bir gönderim var, bitmesini bekleyin.")
    # "mükellef_id:kanal" çiftleri; önizlemede olmayan kanal (ör. sonradan kapatılan WhatsApp) yok sayılır
    allowed = set(pv.kanallar) if settings.load().whatsapp_enabled else {"mail"}
    secim: dict[int, set[str]] = {}
    for item in kanal:
        mid, _, k = item.partition(":")
        if mid.isdigit() and k in allowed:
            secim.setdefault(int(mid), set()).add(k)
    job_id = jobs.create_job(pv, set(dosya), secim)
    if job_id is None:
        return render(request, "partials/error.html", message="Gönderilecek dosya veya kanal seçilmedi.")
    jobs.runner.start(job_id)
    return render(request, "partials/job.html", job=jobs.status(job_id))


@app.get("/is/{job_id}", response_class=HTMLResponse)
def is_durum(request: Request, job_id: int):
    return render(request, "partials/job.html", job=jobs.status(job_id))


@app.post("/is/{job_id}/devam", response_class=HTMLResponse)
def is_devam(request: Request, job_id: int):
    if not jobs.runner.start(job_id):
        return render(request, "partials/error.html", message="Devam eden bir gönderim var.")
    return render(request, "partials/job.html", job=jobs.status(job_id))


@app.post("/is/{job_id}/tekrar", response_class=HTMLResponse)
def is_tekrar(request: Request, job_id: int):
    if jobs.runner.is_busy():
        return render(request, "partials/error.html", message="Devam eden bir gönderim var.")
    jobs.retry_failed(job_id)
    jobs.runner.start(job_id)
    return render(request, "partials/job.html", job=jobs.status(job_id))


@app.post("/is/{job_id}/durdur", response_class=HTMLResponse)
def is_durdur(request: Request, job_id: int):
    if jobs.runner.current_job == job_id:
        jobs.runner.stop()
    return render(request, "partials/job.html", job=jobs.status(job_id))


# --- Mükellefler ---


def _is_htmx(request: Request) -> bool:
    return request.headers.get("HX-Request") == "true"


def _hx_redirect(url: str) -> Response:
    """htmx isteğine tam sayfa yönlendirme (düzenleme paneli kapanır, liste yenilenir)."""
    return Response(status_code=204, headers={"HX-Redirect": url})


@app.get("/mukellefler", response_class=HTMLResponse)
def mukellefler(request: Request, q: str = "", sayfa: int = 1, filtre: str = "tumu", pasif: bool = False):
    if pasif and filtre == "tumu":  # eski adresler (?pasif=true)
        filtre = "pasif"
    if filtre not in mukellef_repo.FILTERS:
        filtre = "tumu"
    rows, total = mukellef_repo.search(q, sayfa, filtre=filtre)
    ctx = dict(
        rows=rows,
        total=total,
        q=q,
        sayfa=sayfa,
        filtre=filtre,
        per_page=50,
        pages=max(1, -(-total // 50)),
        son=mukellef_repo.last_sends([r["id"] for r in rows]),
        counts=mukellef_repo.filter_counts(),
    )
    if _is_htmx(request) and request.headers.get("HX-Target") == "mukellef-list":
        return render(request, "partials/mukellef_table.html", **ctx)
    return render(request, "mukellefler.html", active="mukellefler", **ctx)


def _panel(request: Request, m: MukellefInput, mid: int | None, errors: dict, aktif: int = 1) -> HTMLResponse:
    return render(
        request,
        "partials/mukellef_panel.html",
        m=m,
        mid=mid,
        errors=errors,
        aktif=aktif,
        recent=[(r, json.loads(r["dosyalar"])) for r in mukellef_repo.recent_sends(mid)] if mid else [],
    )


@app.get("/mukellefler/yeni/panel", response_class=HTMLResponse)
def mukellef_yeni_panel(request: Request, firma: str = ""):
    return _panel(request, MukellefInput(firma_unvani=firma), None, {})


@app.get("/mukellefler/{mid}/panel", response_class=HTMLResponse)
def mukellef_panel(request: Request, mid: int):
    row = mukellef_repo.get(mid)
    if row is None:
        return render(request, "partials/error.html", message="Mükellef bulunamadı.")
    m = MukellefInput(**{f: row[f] or "" for f in mukellef_repo.FIELDS})
    return _panel(request, m, mid, {}, row["aktif"])


@app.get("/mukellefler/yeni", response_class=HTMLResponse)
def mukellef_yeni(request: Request, firma: str = ""):
    return render(
        request, "mukellef_form.html", active="mukellefler", m=MukellefInput(firma_unvani=firma), mid=None, errors={}
    )


@app.get("/mukellefler/{mid}", response_class=HTMLResponse)
def mukellef_duzenle(request: Request, mid: int):
    row = mukellef_repo.get(mid)
    if row is None:
        return RedirectResponse("/mukellefler", 303)
    m = MukellefInput(**{f: row[f] or "" for f in mukellef_repo.FIELDS})
    return render(
        request, "mukellef_form.html", active="mukellefler", m=m, mid=mid, aktif=row["aktif"], errors={}
    )


@app.post("/mukellefler/kaydet", response_class=HTMLResponse)
def mukellef_kaydet(
    request: Request,
    mid: int | None = Form(None),
    firma_unvani: str = Form(""),
    vergi_no: str = Form(""),
    tc_no: str = Form(""),
    telefon: str = Form(""),
    mail: str = Form(""),
):
    data = MukellefInput(firma_unvani, vergi_no, tc_no, telefon, mail)
    try:
        if mid:
            mukellef_repo.update(mid, data)
        else:
            mukellef_repo.create(data)
    except ValidationError as exc:
        if _is_htmx(request):
            row = mukellef_repo.get(mid) if mid else None
            return _panel(request, data, mid, exc.errors, row["aktif"] if row else 1)
        return render(
            request, "mukellef_form.html", active="mukellefler", m=data, mid=mid, errors=exc.errors, aktif=1
        )
    invalidate_header()
    url = "/mukellefler?q=" + quote(firma_unvani)
    return _hx_redirect(url) if _is_htmx(request) else RedirectResponse(url, 303)


@app.post("/mukellefler/{mid}/aktif")
def mukellef_aktif(request: Request, mid: int, aktif: int = Form(...)):
    mukellef_repo.set_active(mid, bool(aktif))
    invalidate_header()
    if _is_htmx(request):
        return _hx_redirect("/mukellefler" + ("" if aktif else "?filtre=pasif"))
    return RedirectResponse(f"/mukellefler/{mid}", 303)


@app.get("/mukellefler-disa-aktar")
def mukellef_disa_aktar():
    content = excel_io.export_mukellefler()
    filename = f"mukellefler_{date.today():%Y%m%d}.xlsx"
    return Response(
        content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.get("/ice-aktar/ornek")
def ice_aktar_ornek():
    return Response(
        excel_io.sample_workbook(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="ornek_mukellef_listesi.xlsx"'},
    )


@app.get("/ice-aktar", response_class=HTMLResponse)
def ice_aktar_page(request: Request):
    return render(request, "ice_aktar.html", active="mukellefler")


@app.post("/ice-aktar/onizle", response_class=HTMLResponse)
def ice_aktar_onizle(request: Request, dosya: UploadFile):
    try:
        pv = excel_io.build_preview(dosya.file.read())
    except excel_io.ExcelFormatError as exc:
        return render(request, "partials/error.html", message=str(exc))
    token = os.urandom(8).hex()
    with _import_lock:
        _import_previews.clear()  # tek kullanıcı: sadece son önizleme geçerli
        _import_previews[token] = pv
    return render(request, "partials/import_preview.html", pv=pv, token=token)


@app.post("/ice-aktar/onayla", response_class=HTMLResponse)
def ice_aktar_onayla(request: Request, token: str = Form(...)):
    with _import_lock:
        pv = _import_previews.pop(token, None)
    if pv is None:
        return render(request, "partials/error.html", message="Önizlemenin süresi doldu, dosyayı tekrar seçin.")
    try:
        added, updated = excel_io.apply_preview(pv)
    except Exception as exc:
        log.exception("İçe aktarma başarısız")
        return render(request, "partials/error.html", message=f"İçe aktarma yapılamadı, hiçbir kayıt değişmedi: {exc}")
    invalidate_header()
    return render(request, "partials/import_done.html", added=added, updated=updated, skipped=pv.count("hatali"))


# --- Eşleşmeyen klasörler ---


@app.get("/eslesmeyenler", response_class=HTMLResponse)
def eslesmeyenler(request: Request):
    cfg = settings.load()
    error = ""
    items = []
    try:
        folders = scanner.list_person_folders(cfg.zirvedata_path)
    except scanner.ScanError as exc:
        folders, error = [], str(exc)
    matcher = Matcher(mukellef_repo.for_matching(), mukellef_repo.manual_matches())
    for entry in sorted(folders, key=lambda e: e.name.casefold()):
        mid, how = matcher.match(entry.name)
        if mid is None:
            items.append((entry.name, how, matcher.suggestions(entry.name)))
    return render(
        request,
        "eslesmeyenler.html",
        active="eslesmeyenler",
        items=items,
        error=error,
        total=len(folders),
        manual=mukellef_repo.manual_match_rows(),
        all_mukellef=mukellef_repo.all_rows(include_passive=False),
    )


@app.post("/eslesme")
def eslesme_kaydet(klasor: str = Form(...), mukellef_id: int = Form(...)):
    mukellef_repo.save_manual_match(klasor, mukellef_id)
    invalidate_header()
    return RedirectResponse("/eslesmeyenler", 303)


@app.post("/eslesme/sil")
def eslesme_sil(klasor_norm: str = Form(...)):
    mukellef_repo.delete_manual_match(klasor_norm)
    invalidate_header()
    return RedirectResponse("/eslesmeyenler", 303)


# --- Geçmiş ---


def _history_rows(baslangic: str, bitis: str, q: str, durum: str, kanal: str = ""):
    where, params = ["date(COALESCE(k.sent_at, i.created_at)) BETWEEN ? AND ?"], [baslangic, bitis]
    if kanal:
        where.append("k.kanal = ?")
        params.append(kanal)
    if q.strip():
        where.append("(k.firma_unvani LIKE ? OR k.alicilar LIKE ?)")
        params += [f"%{q.strip()}%"] * 2
    if durum:
        where.append("k.durum = ?")
        params.append(durum)
    with db.connect() as conn:
        return conn.execute(
            "SELECT k.*, i.baslangic, i.bitis, i.created_at AS is_tarihi FROM gonderim_kalem k "
            "JOIN gonderim_isi i ON i.id = k.is_id WHERE " + " AND ".join(where) +
            " ORDER BY k.id DESC LIMIT 1000",
            params,
        ).fetchall()


def _recipients_text(row) -> str:
    items = [a.strip() for a in row["alicilar"].split(";") if a.strip()]
    if row["kanal"] == "whatsapp":
        items = [whatsapp.display_phone(a) for a in items]
    return "; ".join(items)


@app.get("/gecmis", response_class=HTMLResponse)
def gecmis(request: Request, baslangic: str = "", bitis: str = "", q: str = "", durum: str = "", kanal: str = ""):
    today = date.today()
    baslangic = baslangic or today.replace(day=1).isoformat()
    bitis = bitis or today.isoformat()
    # Özet sayılar durum süzgecinden bağımsızdır; kartlar aynı zamanda durum süzgecidir
    all_rows = _history_rows(baslangic, bitis, q, "", kanal)
    counts = {k: sum(1 for r in all_rows if r["durum"] == k) for k in ("gonderildi", "hata", "bekliyor")}
    by_kanal = {k: sum(1 for r in all_rows if r["kanal"] == k) for k in KANAL_LABELS}
    groups: list[dict] = []
    index: dict[int, dict] = {}
    for r in all_rows:
        g = index.get(r["is_id"])
        if g is None:
            g = index[r["is_id"]] = {
                "is_id": r["is_id"], "tarih": r["is_tarihi"], "baslangic": r["baslangic"], "bitis": r["bitis"],
                "rows": [], "toplam": 0, "hata": 0,
            }
            groups.append(g)
        g["toplam"] += 1
        g["hata"] += r["durum"] == "hata"
        if not durum or r["durum"] == durum:
            g["rows"].append((r, json.loads(r["dosyalar"]), _recipients_text(r)))
    return render(
        request,
        "gecmis.html",
        active="gecmis",
        groups=[g for g in groups if g["rows"]],
        counts=counts,
        by_kanal=by_kanal,
        baslangic=baslangic,
        bitis=bitis,
        q=q,
        durum=durum,
        kanal=kanal,
        busy=jobs.runner.is_busy(),
    )


@app.get("/gecmis/disa-aktar")
def gecmis_disa_aktar(baslangic: str, bitis: str, q: str = "", durum: str = "", kanal: str = ""):
    rows = _history_rows(baslangic, bitis, q, durum, kanal)
    labels = {"gonderildi": "Gönderildi", "hata": "Hata", "bekliyor": "Bekliyor"}
    data = [
        [
            _trdate(r["sent_at"] or r["is_tarihi"]),
            KANAL_LABELS.get(r["kanal"], r["kanal"]),
            r["firma_unvani"],
            _recipients_text(r),
            ", ".join(d["ad"] for d in json.loads(r["dosyalar"])),
            labels.get(r["durum"], r["durum"]),
            r["hata"],
        ]
        for r in rows
    ]
    content = excel_io.export_table(
        "Gönderim Geçmişi", ["Tarih", "Kanal", "Firma", "Alıcılar", "Dosyalar", "Durum", "Hata"], data
    )
    return Response(
        content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="gonderim_gecmisi_{baslangic}_{bitis}.xlsx"'},
    )


# --- Ayarlar ---


def _folder_check(path: str, subpaths: list[str]) -> tuple[bool | None, str]:
    """(durum, açıklama). Klasör ayarlanmamışsa durum None."""
    if not path:
        return None, ""
    try:
        folders = scanner.list_person_folders(path)
    except scanner.ScanError as exc:
        return False, str(exc)
    sample = folders[:50]
    counts = [
        f"{sub}: {sum(1 for e in sample if scanner.resolve_subpath(e.path, scanner.split_subpath(sub)))}"
        for sub in subpaths
    ]
    return True, (
        f"{len(folders)} kişi klasörü bulundu. Örneklenen {len(sample)} klasörde bulunan tahakkuk klasörü sayısı: "
        + ", ".join(counts)
    )


# Mail şablonunda kullanılabilen alanlar (ayarlar sayfasında etiket olarak gösterilir).
# Tarih alanları artık eklenemez; eski şablonlarda varsa çalışmaya devam eder.
TEMPLATE_FIELDS = [
    ("firma", "Firma adı"),
    ("baslangic", "Başlangıç tarihi"),
    ("bitis", "Bitiş tarihi"),
    ("dosya_listesi", "Dosya listesi"),
]
INSERTABLE_FIELDS = [f for f in TEMPLATE_FIELDS if f[0] in ("firma", "dosya_listesi")]


def _settings_ctx(request: Request, cfg: settings.Settings, **extra) -> HTMLResponse:
    connected = (
        oauth.is_connected(cfg.azure_client_id, cfg.sender_email)
        if cfg.mail_mode == "hotmail" and cfg.azure_client_id
        else False
    )
    has_password = mailer.has_smtp_password(cfg)
    has_wa_token = whatsapp.has_token(cfg)
    folder_ok, folder_info = _folder_check(cfg.zirvedata_path, cfg.tahakkuk_paths)
    # Sol menüdeki durum göstergeleri: True tamam, False eksik, None (WhatsApp kapalı) sayılmaz
    status = {
        "klasor": bool(folder_ok),
        "mail": bool(cfg.sender_email) and (connected if cfg.mail_mode == "hotmail" else has_password),
        "sablon": bool(cfg.subject_template.strip() and richtext.html_to_text(cfg.body_template).strip()),
        "whatsapp": (bool(cfg.wa_phone_number_id) and has_wa_token) if cfg.whatsapp_enabled else None,
    }
    counted = [v for v in status.values() if v is not None]
    return render(
        request,
        "ayarlar.html",
        active="ayarlar",
        cfg=cfg,
        connected=connected,
        has_password=has_password,
        has_wa_token=has_wa_token,
        status=status,
        progress=(sum(counted), len(counted)),
        mukellef_count=mukellef_repo.search("", 1, 1)[1],
        wa_param_fields=whatsapp.PARAM_FIELDS,
        wa_insertable_fields=whatsapp.INSERTABLE_FIELDS,
        # Eski (numaralı) kayıtlar da etiketli gösterilir
        wa_body=whatsapp.named_body(cfg.wa_template_body, cfg.wa_body_params),
        data_dir=str(settings.data_dir()),
        folder_ok=folder_ok,
        folder_info=folder_info,
        body_html=richtext.sanitize(cfg.body_template) if cfg.body_is_html else richtext.plain_to_html(cfg.body_template),
        default_subject=settings.DEFAULT_SUBJECT,
        default_body_html=richtext.plain_to_html(settings.DEFAULT_BODY),
        placeholders=INSERTABLE_FIELDS,
        placeholders_js=dict(TEMPLATE_FIELDS),
        sample_start=date.today().replace(day=1).strftime("%d.%m.%Y"),
        sample_end=date.today().strftime("%d.%m.%Y"),
        **extra,
    )


@app.get("/ayarlar", response_class=HTMLResponse)
def ayarlar(request: Request):
    return _settings_ctx(request, settings.load())


@app.post("/ayarlar", response_class=HTMLResponse)
def ayarlar_kaydet(
    request: Request,
    zirvedata_path: str = Form(""),
    tahakkuk_paths: str = Form(""),
    mail_mode: str = Form("gmail"),
    sender_email: str = Form(""),
    gmail_password: str = Form(""),
    smtp_password: str = Form(""),
    sender_name: str = Form(""),
    azure_client_id: str = Form(""),
    smtp_host: str = Form(""),
    smtp_port: int = Form(587),
    smtp_security: str = Form("starttls"),
    subject_template: str = Form(...),
    body_template: str = Form(...),
    body_format: str = Form("text"),
    send_delay_sec: float = Form(2.0),
    max_mail_mb: float = Form(20.0),
    whatsapp_enabled: bool = Form(False),
    wa_phone_number_id: str = Form(""),
    wa_template_name: str = Form(""),
    wa_template_lang: str = Form(""),
    wa_token: str = Form(""),
    wa_template_body: str = Form(settings.DEFAULT_WA_BODY),
    wa_template_footer: str = Form(""),
):
    subpaths = ["/".join(scanner.split_subpath(line)) for line in tahakkuk_paths.splitlines()]
    cfg = settings.Settings(
        zirvedata_path=zirvedata_path.strip().strip('"'),
        tahakkuk_paths=[s for s in subpaths if s] or list(scanner.DEFAULT_SUBPATHS),
        mail_mode=mail_mode if mail_mode in ("gmail", "hotmail", "smtp") else "gmail",
        sender_email=sender_email.strip(),
        sender_name=sender_name.strip(),
        azure_client_id=azure_client_id.strip(),
        smtp_host=smtp_host.strip(),
        smtp_port=smtp_port,
        smtp_security=smtp_security if smtp_security in mailer.SECURE_MODES else "starttls",
        subject_template=subject_template,
        body_template=(
            richtext.sanitize(body_template) if body_format == "html" else body_template.replace("\r\n", "\n")
        ),
        body_is_html=body_format == "html",
        send_delay_sec=max(0.0, send_delay_sec),
        max_mail_mb=min(max(1.0, max_mail_mb), 25.0),
        whatsapp_enabled=whatsapp_enabled,
        wa_phone_number_id=mukellef_repo.digits_only(wa_phone_number_id),
        wa_template_name=wa_template_name.strip() or settings.Settings.wa_template_name,
        wa_template_lang=wa_template_lang.strip() or settings.Settings.wa_template_lang,
        # {{1}}, {{2}}, ... değişkenlerine yazılacak alanlar metindeki etiketlerin sırasıdır
        wa_body_params=whatsapp.meta_body(wa_template_body)[1],
        wa_template_body=wa_template_body.replace("\r\n", "\n").strip(),
        wa_template_footer=" ".join(wa_template_footer.split()),
    )
    settings.save(cfg)
    invalidate_header()
    # Gmail uygulama şifresi "abcd efgh ijkl mnop" biçiminde gösterilir; boşluklar şifrenin parçası değil
    password = gmail_password.replace(" ", "") if cfg.mail_mode == "gmail" else smtp_password
    password_error = ""
    if password and cfg.mail_mode in ("gmail", "smtp"):
        if not cfg.sender_email:
            password_error = "Şifre kaydedilmedi: önce gönderen mail adresini girin."
        else:
            try:
                mailer.set_smtp_password(cfg, password)
            except Exception as exc:
                log.exception("Şifre kaydedilemedi")
                password_error = f"Şifre kaydedilemedi: {exc}"
    token = "".join(wa_token.split())
    if token:
        if not cfg.wa_phone_number_id:
            password_error = "WhatsApp erişim anahtarı kaydedilmedi: önce Phone Number ID'yi girin."
        else:
            try:
                whatsapp.set_token(cfg, token)
            except Exception as exc:
                log.exception("WhatsApp erişim anahtarı kaydedilemedi")
                password_error = f"WhatsApp erişim anahtarı kaydedilemedi: {exc}"
    return _settings_ctx(request, cfg, saved=True, password_error=password_error)


@app.post("/ayarlar/klasor-sec", response_class=HTMLResponse)
def klasor_sec():
    """Bilgisayarın kendi klasör seçme penceresini ayrı süreçte açar (tkinter ana iş parçacığında çalışmalı)."""
    # Konsolsuz .exe'de stdout olmayabileceği için sonuç geçici dosyayla alınır
    out_file = settings.data_dir() / "secilen_klasor.txt"
    out_file.unlink(missing_ok=True)
    base = [sys.executable] if getattr(sys, "frozen", False) else [sys.executable, "-m", "app.main"]
    try:
        subprocess.run([*base, "--pick-folder", str(out_file)], timeout=600)
        out = out_file.read_text(encoding="utf-8").strip() if out_file.exists() else ""
    except Exception:
        log.exception("Klasör seçme penceresi açılamadı")
        out = ""
    finally:
        out_file.unlink(missing_ok=True)
    return PlainTextResponse(out)


@app.post("/ayarlar/hesap-bagla", response_class=HTMLResponse)
def hesap_bagla(request: Request):
    cfg = settings.load()
    try:
        state = oauth.device_flow.start(cfg.azure_client_id)
    except Exception as exc:
        return render(request, "partials/error.html", message=f"Giriş başlatılamadı: {exc}")
    return render(request, "partials/oauth.html", state=state)


@app.get("/ayarlar/hesap-durum", response_class=HTMLResponse)
def hesap_durum(request: Request):
    return render(request, "partials/oauth.html", state=oauth.device_flow.state)


@app.post("/ayarlar/hesap-kaldir")
def hesap_kaldir():
    cfg = settings.load()
    try:
        oauth.disconnect(cfg.azure_client_id)
    except oauth.OAuthError:
        pass
    return RedirectResponse("/ayarlar", 303)


@app.post("/ayarlar/test-mail", response_class=HTMLResponse)
def test_mail(request: Request, alici: str = Form("")):
    cfg = settings.load()
    to = alici.strip() or cfg.sender_email
    if not mukellef_repo.is_valid_email(to):
        return render(request, "partials/error.html", message="Test maili için geçerli tek bir mail adresi girin.")
    try:
        # Şablonun biçimlendirmesi de görülebilsin diye örnek değerlerle eklenir
        today = date.today()
        intro = "Bu bir test mailidir. Mail ayarlarınız çalışıyor. Şablonunuz aşağıdaki gibi görünecek:"
        text, html_body = mailer.render_body(
            cfg,
            "ÖRNEK FİRMA",
            ["ornek_tahakkuk.pdf"],
            baslangic=today.replace(day=1).strftime("%d.%m.%Y"),
            bitis=today.strftime("%d.%m.%Y"),
        )
        msg = mailer.build_message(
            cfg.sender_email,
            cfg.sender_name,
            [to],
            "Müşavir Postası - Test",
            f"{intro}\n\n{text}",
            [],
            f"<p><i>{intro}</i></p><hr>{html_body}" if html_body is not None else None,
        )
        with mailer.MailSession(cfg) as session:
            session.send(msg)
    except Exception as exc:
        log.warning("Test maili gönderilemedi: %s", exc)
        return render(request, "partials/error.html", message=f"Test maili gönderilemedi: {exc}")
    return HTMLResponse(f'<p class="ok">Test maili {html.escape(to)} adresine gönderildi.</p>')


@app.post("/ayarlar/test-whatsapp", response_class=HTMLResponse)
def test_whatsapp(request: Request, telefon: str = Form("")):
    cfg = settings.load()
    to = whatsapp.normalize_phone(telefon)
    if to is None:
        return render(request, "partials/error.html", message="Test mesajı için geçerli bir telefon numarası girin (ör. 0532 123 45 67).")
    today = date.today()
    name = "ornek_tahakkuk.pdf"
    params = whatsapp.template_params(
        cfg,
        firma="ÖRNEK FİRMA",
        baslangic=today.replace(day=1).strftime("%d.%m.%Y"),
        bitis=today.strftime("%d.%m.%Y"),
        dosya_adi=name,
    )
    try:
        with whatsapp.WhatsAppSession(cfg) as session:
            media_id = session.upload(name, whatsapp.sample_pdf(), "application/pdf")
            session.send_document(to, media_id, name, params)
    except Exception as exc:
        log.warning("WhatsApp test mesajı gönderilemedi: %s", exc)
        return render(request, "partials/error.html", message=f"Test mesajı gönderilemedi: {exc}")
    return HTMLResponse(
        f'<p class="ok">Test mesajı {html.escape(whatsapp.display_phone(to))} numarasına gönderildi. '
        "Telefona birkaç saniye içinde ulaşmalı; ulaşmazsa numaranın WhatsApp kullandığını kontrol edin.</p>"
    )


# --- Başlatma ---


def _setup_logging() -> None:
    handler = RotatingFileHandler(settings.log_dir() / "app.log", maxBytes=1_000_000, backupCount=5, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(handler)


def _pick_folder(out_file: str) -> None:
    import tkinter as tk
    from tkinter import filedialog

    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    path = filedialog.askdirectory(title="Zirvedata klasörünü seçin")
    root.destroy()
    with open(out_file, "w", encoding="utf-8") as fh:
        fh.write(os.path.normpath(path) if path else "")


def app_url(port: int) -> str:
    return f"http://{HOSTNAME}/" if port == 80 else f"http://{HOSTNAME}:{port}/"


def _get(port: int, path: str, timeout: float = 1) -> str | None:
    try:
        with urllib.request.urlopen(f"http://{HOST}:{port}{path}", timeout=timeout) as resp:
            return resp.read().decode()
    except OSError:
        return None


def _running_port() -> int | None:
    """Program zaten çalışıyorsa portunu döner."""
    for port in PORTS:
        if _get(port, PING_PATH) == APP_ID:
            return port
    return None


def _version_tuple(v: str | None) -> tuple[int, ...]:
    """'0.3.0' -> (0, 3, 0). Sürüm bildirmeyen eski kopyalar (0.2.x ve öncesi) için ()."""
    parts = []
    for p in (v or "").strip().lstrip("v").split("."):
        if not p.isdigit():
            break
        parts.append(int(p))
    return tuple(parts)


def _listening_pid_windows(netstat_output: str, port: int) -> int | None:
    """`netstat -ano -p TCP` çıktısında 127.0.0.1:<port>'u dinleyen süreç. Durum sütunu
    Windows diline göre değiştiği için dinleyen soket karşı adresin 0.0.0.0:0 olmasından anlaşılır."""
    for line in netstat_output.splitlines():
        cols = line.split()
        if len(cols) >= 5 and cols[0].upper() == "TCP" and cols[1] == f"{HOST}:{port}" and cols[2] == "0.0.0.0:0":
            return int(cols[-1]) if cols[-1].isdigit() else None
    return None


def _listening_pid(port: int) -> int | None:
    try:
        if sys.platform == "win32":
            out = subprocess.run(
                ["netstat", "-ano", "-p", "TCP"], capture_output=True, text=True, timeout=10,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            ).stdout
            return _listening_pid_windows(out, port)
        out = subprocess.run(
            ["lsof", "-t", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN"], capture_output=True, text=True, timeout=10
        ).stdout.split()
        return int(out[0]) if out and out[0].isdigit() else None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def _kill(pid: int) -> None:
    if sys.platform == "win32":
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/F"], capture_output=True, timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    else:
        import signal

        os.kill(pid, signal.SIGTERM)


def _stop_running(port: int, version: str | None) -> bool:
    """Çalışan kopyayı kapatır, kapandığında True döner."""
    if version is not None:
        # 0.3.0 ve sonrası: kendini düzgünce kapatır (devam eden gönderimi önce durdurur)
        req = urllib.request.Request(
            f"http://{HOST}:{port}{SHUTDOWN_PATH}", method="POST", data=b"", headers={SHUTDOWN_HEADER: "kapat"}
        )
        try:
            urllib.request.urlopen(req, timeout=5).close()
        except OSError:
            log.warning("Çalışan kopyaya kapatma isteği gönderilemedi")
    else:
        # Eski sürümler kapatma isteğini bilmez: porttaki süreç sonlandırılır. Süreç, kimlik
        # kontrolüne (PING_PATH) bu programın yanıtını verdiği için başka bir programa dokunulmaz.
        pid = _listening_pid(port)
        if pid is None or pid == os.getpid():
            return False
        log.info("Eski sürüm (pid %s) kapatılıyor", pid)
        try:
            _kill(pid)
        except OSError:
            log.exception("Eski sürüm kapatılamadı")
            return False
    for _ in range(40):
        if _get(port, PING_PATH, timeout=0.5) != APP_ID:
            return True
        time.sleep(0.5)
    return False


def _replace_or_open(port: int) -> bool:
    """Zaten açık bir kopya var. Aynı veya daha yeni sürümse tarayıcıda açılır (False);
    daha eskiyse kapatılır ve bu sürüm onun yerine başlar (True)."""
    version = _get(port, VERSION_PATH)
    if _version_tuple(version) >= _version_tuple(__version__):
        webbrowser.open(app_url(port))
        return False
    log.info("Çalışan eski sürüm (%s) bu sürümle (%s) değiştiriliyor", version or "0.2 veya öncesi", __version__)
    if _stop_running(port, version):
        return True
    # Kapatılamadıysa eski kopya her iki sürümün de tanıdığı eski adresle açılır
    log.error("Çalışan eski sürüm kapatılamadı")
    webbrowser.open(f"http://{LEGACY_HOSTNAME}/" if port == 80 else f"http://{LEGACY_HOSTNAME}:{port}/")
    return False


def _bind() -> socket.socket:
    """İlk uygun portu açar. Soket önceden açılıp uvicorn'a verilir; böylece port kontrolü ile
    sunucunun başlaması arasında başka bir program araya giremez."""
    last_error: OSError | None = None
    for port in PORTS:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if sys.platform == "win32":
            # Windows'ta SO_REUSEADDR başka programın portu ele geçirmesine izin verir; tersini iste
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            # Program kapanıp hemen açılınca eski bağlantılar (TIME_WAIT) portu bırakana kadar
            # "Address already in use" alınmasın (uvicorn da varsayılan olarak böyle yapar)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((HOST, port))
            return sock
        except OSError as exc:
            sock.close()
            last_error = exc
    message = f"Program başlatılamadı, portlar kullanımda {PORTS}: {last_error}"
    log.error(message)
    raise SystemExit(message)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--pick-folder", metavar="CIKTI_DOSYASI")
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    if args.pick_folder:
        _pick_folder(args.pick_folder)
        return

    _setup_logging()
    running = _running_port()
    if running is not None and not _replace_or_open(running):
        return

    # Eski kopya yeni kapatıldıysa işletim sisteminin portu bırakması birkaç saniye sürebilir
    for attempt in range(6 if running is not None else 1):
        try:
            sock = _bind()
            break
        except SystemExit:
            if attempt == 5 or running is None:
                raise
            time.sleep(1)
    url = app_url(sock.getsockname()[1])
    log.info("Uygulama başlatılıyor (sürüm %s): %s", __version__, url)
    if sys.stdout is not None:
        # Terminalden çalıştırıldığında programın açık olduğu belli olsun (.exe'de konsol yok)
        print(f"Müşavir Postası çalışıyor: {url}")
        print("Bu pencere açık kaldığı sürece program çalışır. Kapatmak için Ctrl+C.", flush=True)
    if not args.no_browser:
        threading.Timer(1.0, webbrowser.open, args=(url,)).start()

    import uvicorn

    # PyInstaller --noconsole ile stdout olmadığından uvicorn'un konsol loglaması kapatılır
    global _server
    config = uvicorn.Config(app, log_config=None, access_log=False)
    _server = uvicorn.Server(config)
    _server.run(sockets=[sock])


if __name__ == "__main__":
    main()
