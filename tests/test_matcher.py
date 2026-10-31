from app.matcher import Matcher, normalize


def test_normalize_turkish_case_and_chars():
    assert normalize("ÇELİK İNŞAAT") == normalize("celik insaat") == normalize("Çelik  İnşaat")
    assert normalize("IŞIK") == normalize("ışık") == "isik"


def test_normalize_underscore_folder_names():
    assert normalize("AHMET_YILMAZ") == normalize("AHMET YILMAZ")
    assert normalize("ÇELİK_İNŞAAT_TİC._LTD._ŞTİ.") == normalize("Çelik İnşaat Ticaret Limited Şirketi")
    assert normalize("DEMİR__GIDA_A.Ş.") == normalize("DEMİR GIDA ANONİM ŞİRKETİ")
    import unicodedata
    assert normalize(unicodedata.normalize("NFD", "E_BİLDİRGE")) == normalize("E_BILDIRGE") == "e bildirge"


def test_normalize_company_suffixes():
    a = normalize("ABC Ticaret Limited Şirketi")
    assert a == normalize("ABC TİC. LTD. ŞTİ.")
    assert normalize("XYZ A.Ş.") == normalize("XYZ ANONİM ŞİRKETİ") == "xyz as"


def test_matcher_exact_manual_and_ambiguous():
    rows = [
        (1, "AHMET YILMAZ", normalize("AHMET YILMAZ")),
        (2, "ABC TİC. LTD. ŞTİ.", normalize("ABC TİC. LTD. ŞTİ.")),
        (3, "AYNI AD", normalize("AYNI AD")),
        (4, "Aynı Ad", normalize("Aynı Ad")),
    ]
    m = Matcher(rows, {normalize("A. YILMAZ ESKI"): 1})
    assert m.match("ahmet yılmaz") == (1, "otomatik")
    assert m.match("ABC Ticaret Limited Şirketi") == (2, "otomatik")
    assert m.match("A. Yılmaz Eski") == (1, "manuel")
    assert m.match("AYNI AD")[0] is None
    assert m.match("Bilinmeyen")[0] is None


def test_suggestions():
    rows = [(1, "MEHMET DEMİR", normalize("MEHMET DEMİR")), (2, "AYŞE KAYA", normalize("AYŞE KAYA"))]
    m = Matcher(rows, {})
    best, score = m.suggestions("MEHMET DEMIRR")[0]
    assert best.id == 1 and score > 80
