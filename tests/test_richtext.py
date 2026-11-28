from app import richtext


def test_sanitize_keeps_formatting_and_drops_dangerous_parts():
    dirty = (
        '<b>Kalın</b> <font color="#ff0000" size="5" onclick="x()">kırmızı</font>'
        '<span style="color: blue; background-image: url(javascript:x)">mavi</span>'
        '<script>alert(1)</script><a href="javascript:x">bağlantı</a><img src=x onerror=alert(1)>'
        '<div style="font-size: 18px; position: fixed">yazı</div><font color="red;x" size="9">y</font>'
    )
    out = richtext.sanitize(dirty)
    assert '<b>Kalın</b>' in out
    assert '<font color="#ff0000" size="5">kırmızı</font>' in out
    assert '<span style="color: blue">mavi</span>' in out
    assert '<div style="font-size: 18px">yazı</div>' in out
    assert "<font>y</font>" in out
    for bad in ("script", "alert", "onclick", "onerror", "<a", "<img", "url(", "position"):
        assert bad not in out


def test_sanitize_escapes_text_and_closes_tags():
    assert richtext.sanitize("1 < 2 & <b>açık") == "1 &lt; 2 &amp; <b>açık</b>"
    assert richtext.sanitize("<b><i>x</b> y") == "<b><i>x</i></b> y"


def test_plain_and_text_conversion():
    assert richtext.plain_to_html("Sayın <firma>,\n\nmerhaba") == "Sayın &lt;firma&gt;,<br><br>merhaba"
    html = "<div>Sayın <b>X</b>,</div><div><br></div><ul><li>a</li><li>b</li></ul>Saygılar &amp; iyi günler"
    assert richtext.html_to_text(html) == "Sayın X,\n\n- a\n- b\nSaygılar & iyi günler"
    assert richtext.is_empty("<div><br></div>")


def test_sanitize_keeps_highlight():
    html = '<span style="background-color: rgb(254, 240, 138);">vurgu</span><span style="background-color: transparent">x</span>'
    assert richtext.sanitize(html) == (
        '<span style="background-color: rgb(254, 240, 138)">vurgu</span><span style="background-color: transparent">x</span>'
    )
