import smtplib
from datetime import date, datetime

import pytest

from app import jobs, mailer, mukellef_repo, preview, settings
from app.mukellef_repo import MukellefInput
from tests.conftest import make_file


class FakeSession:
    def __init__(self, fail_for: set[str] = frozenset(), fatal_after: int | None = None):
        self.sent = []
        self.fail_for = fail_for
        self.fatal_after = fatal_after

    def __call__(self, cfg):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def send(self, msg):
        if self.fatal_after is not None and len(self.sent) >= self.fatal_after:
            raise mailer.FatalSendError("günlük limit aşıldı")
        to = msg["To"]
        if to in self.fail_for:
            raise smtplib.SMTPRecipientsRefused({to: (550, b"no such user")})
        self.sent.append(msg)


@pytest.fixture
def setup(zirvedata):
    cfg = settings.Settings(zirvedata_path=str(zirvedata), sender_email="buro@hotmail.com", send_delay_sec=0)
    settings.save(cfg)
    for name, vkn, mail in [
        ("AHMET YILMAZ", "1000000001", "ahmet@x.com"),
        ("AYŞE KAYA", "1000000002", "ayse@x.com"),
        ("MAİLSİZ", "1000000003", ""),
    ]:
        mukellef_repo.create(MukellefInput(name, vkn, "", "", mail))
        make_file(zirvedata / name / "DOKÜMANLAR" / "TAHAKKUK" / f"{vkn}_1.pdf", datetime(2026, 10, 10))
        make_file(zirvedata / name / "DOKÜMANLAR" / "TAHAKKUK" / f"{vkn}_2.pdf", datetime(2026, 10, 11))
    make_file(zirvedata / "TANIMSIZ" / "DOKÜMANLAR" / "TAHAKKUK" / "x.pdf", datetime(2026, 10, 10))
    return zirvedata


def _preview(root):
    return preview.build(str(root), date(2026, 10, 1), date(2026, 10, 31))


def _all_ids(pv):
    return {f.id for row in pv.rows for f in row.files}


def test_preview_statuses(setup):
    pv = _preview(setup)
    status = {(r.mukellef["firma_unvani"] if r.mukellef else r.folders[0]): r.status for r in pv.rows}
    assert status == {"AHMET YILMAZ": "hazir", "AYŞE KAYA": "hazir", "MAİLSİZ": "alici_yok", "TANIMSIZ": "eslesmedi"}


def test_job_sends_one_mail_per_mukellef_and_prevents_resend(setup):
    cfg = settings.load()
    cfg.subject_template = "{firma} ({baslangic} - {bitis})"  # eski şablonlardaki tarih alanları çalışmaya devam eder
    settings.save(cfg)
    fake = FakeSession()
    runner = jobs.JobRunner(fake)
    pv = _preview(setup)
    job_id = jobs.create_job(pv, _all_ids(pv))
    runner.start(job_id)
    runner.wait(10)

    st = jobs.status(job_id)
    assert (st.durum, st.toplam, st.gonderildi) == ("tamamlandi", 2, 2)
    assert len(fake.sent) == 2
    assert len(list(fake.sent[0].iter_attachments())) == 2
    assert "01.10.2026" in fake.sent[0]["Subject"]

    pv2 = _preview(setup)
    sent_rows = [r for r in pv2.rows if r.mukellef and r.recipients]
    assert all(r.status == "gonderildi" for r in sent_rows)
    assert all(f.sent_at for r in sent_rows for f in r.files)


def test_recipient_error_continues_and_fatal_error_stops(setup):
    fake = FakeSession(fail_for={"ahmet@x.com"})
    runner = jobs.JobRunner(fake)
    pv = _preview(setup)
    job_id = jobs.create_job(pv, _all_ids(pv))
    runner.start(job_id)
    runner.wait(10)
    st = jobs.status(job_id)
    assert (st.gonderildi, st.hata) == (1, 1)

    # Hatalıları tekrar dene
    fake.fail_for = set()
    jobs.retry_failed(job_id)
    runner.start(job_id)
    runner.wait(10)
    assert jobs.status(job_id).gonderildi == 2


def test_fatal_error_leaves_pending_and_resume(setup):
    fake = FakeSession(fatal_after=1)
    runner = jobs.JobRunner(fake)
    pv = _preview(setup)
    job_id = jobs.create_job(pv, _all_ids(pv))
    runner.start(job_id)
    runner.wait(10)
    st = jobs.status(job_id)
    assert (st.durum, st.gonderildi, st.bekliyor) == ("durduruldu", 1, 1)
    assert "limit" in st.mesaj
    assert [j.id for j in jobs.unfinished_jobs()] == [job_id]

    fake.fatal_after = None
    runner.start(job_id)
    runner.wait(10)
    assert jobs.status(job_id).durum == "tamamlandi"
    assert len(fake.sent) == 2


def test_recover_interrupted(setup):
    pv = _preview(setup)
    job_id = jobs.create_job(pv, _all_ids(pv))
    jobs._set_job(job_id, "calisiyor")
    jobs.recover_interrupted()
    assert jobs.status(job_id).durum == "durduruldu"


def test_large_attachments_split(setup):
    cfg = settings.load()
    cfg.max_mail_mb = 1
    settings.save(cfg)
    folder = setup / "AHMET YILMAZ" / "DOKÜMANLAR" / "TAHAKKUK"
    for i in range(3):
        make_file(folder / f"buyuk_{i}.pdf", datetime(2026, 10, 12), size=500_000)
    fake = FakeSession()
    runner = jobs.JobRunner(fake)
    pv = _preview(setup)
    ahmet_ids = {f.id for r in pv.rows if r.mukellef and r.mukellef["firma_unvani"] == "AHMET YILMAZ" for f in r.files}
    job_id = jobs.create_job(pv, ahmet_ids)
    runner.start(job_id)
    runner.wait(10)
    subjects = [m["Subject"] for m in fake.sent]
    assert len(subjects) == 3 and subjects[0].endswith("(1/3)")
    assert sum(len(list(m.iter_attachments())) for m in fake.sent) == 5


def test_split_attachments_too_big():
    with pytest.raises(ValueError):
        mailer.split_attachments([("a.pdf", 10_000_000)], 1_000_000)


def test_ssl_context_has_certificates():
    # python.org macOS kurulumunda varsayılan depo boş; certifi ile en az bir kök sertifika yüklenmeli
    assert len(mailer.ssl_context().get_ca_certs()) > 0


def test_html_template_sends_html_and_text(setup):
    cfg = settings.load()
    cfg.body_is_html = True
    cfg.body_template = "<p>Sayın <b>{firma}</b>,</p><p>{dosya_listesi}</p>"
    settings.save(cfg)
    fake = FakeSession()
    runner = jobs.JobRunner(fake)
    pv = _preview(setup)
    runner.start(jobs.create_job(pv, _all_ids(pv)))
    runner.wait(10)
    msg = fake.sent[0]
    html = msg.get_body(("html",)).get_content()
    text = msg.get_body(("plain",)).get_content()
    assert "Sayın <b>AHMET YILMAZ</b>" in html and "- 1000000001_1.pdf<br>- 1000000001_2.pdf" in html
    assert "Sayın AHMET YILMAZ," in text and "- 1000000001_2.pdf" in text
    assert len(list(msg.iter_attachments())) == 2


def test_html_template_escapes_values():
    cfg = settings.Settings(body_is_html=True, body_template="<b>{firma}</b> {dosya_listesi}")
    text, html = mailer.render_body(cfg, "A&B <LTD>", ["<x>.pdf"], baslangic="1", bitis="2")
    assert html == "<b>A&amp;B &lt;LTD&gt;</b> - &lt;x&gt;.pdf"
    assert text == "A&B <LTD> - <x>.pdf"


def test_refresh_sent_marks_files_sent_after_preview(setup):
    pv = _preview(setup)
    runner = jobs.JobRunner(FakeSession())
    runner.start(jobs.create_job(pv, _all_ids(pv)))
    runner.wait(10)
    assert not any(f.sent_at for r in pv.rows for f in r.files)
    preview.refresh_sent(pv)
    sent_rows = [r for r in pv.rows if r.mukellef and r.recipients]
    assert all(r.status == "gonderildi" and all(f.sent_at for f in r.files) for r in sent_rows)
