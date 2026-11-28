"""Biçimlendirilmiş mail şablonu: HTML temizleme ve düz metne çevirme.

Şablon ayarlar sayfasındaki düzenleyiciden HTML olarak gelir. Sadece basit biçimlendirme
etiketlerine izin verilir; geri kalan her şey (script, olay öznitelikleri, bağlantılar...) atılır.
"""
from __future__ import annotations

import html
import re
from html.parser import HTMLParser

_ALLOWED_TAGS = {"b", "strong", "i", "em", "u", "s", "strike", "br", "p", "div", "span", "font", "ul", "ol", "li", "blockquote"}
_VOID_TAGS = {"br"}
# Tamamen atılan etiketler (içerikleriyle birlikte)
_DROP_CONTENT = {"script", "style", "head", "title", "iframe", "object", "template", "noscript"}
_STYLE_PROPS = {"color", "background-color", "font-size", "font-weight", "font-style", "text-decoration", "text-align"}
_STYLE_VALUE = re.compile(r"^[#\w\s.,%()-]+$")
_COLOR = re.compile(r"^(#[0-9a-fA-F]{3,8}|[a-zA-Z]+|rgb\(\s*\d{1,3}\s*,\s*\d{1,3}\s*,\s*\d{1,3}\s*\))$")
_ALIGN = {"left", "right", "center", "justify"}


def _clean_style(value: str) -> str:
    out = []
    for decl in value.split(";"):
        if ":" not in decl:
            continue
        prop, val = (p.strip() for p in decl.split(":", 1))
        prop = prop.lower()
        low = val.lower()
        if prop in _STYLE_PROPS and _STYLE_VALUE.match(val) and "url" not in low and "expression" not in low:
            out.append(f"{prop}: {val}")
    return "; ".join(out)


def _clean_attrs(tag: str, attrs: list[tuple[str, str | None]]) -> str:
    out = []
    for name, value in attrs:
        value = (value or "").strip()
        if name == "style":
            value = _clean_style(value)
        elif tag == "font" and name == "color":
            value = value if _COLOR.match(value) else ""
        elif tag == "font" and name == "size":
            value = value if value in {"1", "2", "3", "4", "5", "6", "7"} else ""
        elif name == "align" and tag in {"p", "div"}:
            value = value.lower() if value.lower() in _ALIGN else ""
        else:
            continue
        if value:
            out.append(f' {name}="{html.escape(value, quote=True)}"')
    return "".join(out)


class _Sanitizer(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.open: list[str] = []
        self.dropping = 0

    def handle_starttag(self, tag, attrs):
        if tag in _DROP_CONTENT:
            self.dropping += 1
            return
        if self.dropping or tag not in _ALLOWED_TAGS:
            return
        self.out.append(f"<{tag}{_clean_attrs(tag, attrs)}>")
        if tag not in _VOID_TAGS:
            self.open.append(tag)

    def handle_startendtag(self, tag, attrs):
        if tag in _VOID_TAGS and not self.dropping:
            self.out.append(f"<{tag}>")

    def handle_endtag(self, tag):
        if tag in _DROP_CONTENT:
            self.dropping = max(0, self.dropping - 1)
            return
        if self.dropping or tag not in self.open:
            return
        # Düzgün kapanmamış iç etiketleri de kapat
        while self.open:
            last = self.open.pop()
            self.out.append(f"</{last}>")
            if last == tag:
                break

    def handle_data(self, data):
        if not self.dropping:
            self.out.append(html.escape(data, quote=False))


def sanitize(value: str) -> str:
    parser = _Sanitizer()
    parser.feed(value or "")
    parser.close()
    parser.out.extend(f"</{t}>" for t in reversed(parser.open))
    return "".join(parser.out)


def plain_to_html(text: str) -> str:
    """Eski düz metin şablonu düzenleyicide göstermek için."""
    return html.escape(text or "", quote=False).replace("\r\n", "\n").replace("\n", "<br>")


_BLOCK_END = re.compile(r"</(p|div|li|blockquote)\s*>", re.I)
_TAG = re.compile(r"<[^>]*>")


def html_to_text(value: str) -> str:
    """HTML mailin düz metin karşılığı (HTML göstermeyen mail programları için)."""
    text = re.sub(r"<br\s*/?>", "\n", value or "", flags=re.I)
    text = re.sub(r"<li[^>]*>", "- ", text, flags=re.I)
    text = _BLOCK_END.sub("\n", text)
    text = html.unescape(_TAG.sub("", text))
    text = re.sub(r"[ \t]+\n", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def is_empty(value: str) -> bool:
    return not html_to_text(value).strip()
