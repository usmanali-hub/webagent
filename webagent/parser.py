"""HTML parsing for the simulated web, using html.parser only.

A parsed page exposes exactly what the agent is allowed to see: title,
headings, paragraphs (the extractable text), links (text, href, title /
aria-label), forms (action, method, fields, submit buttons) and standalone
buttons. Link text is deliberately kept out of the paragraph text so answer
extraction cannot "answer" from a navigation label.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse, urlunparse


@dataclass
class Link:
    text: str
    href: str
    title: str = ""          # title / aria-label attribute, if any

    def descriptor(self) -> str:
        return f"{self.text} {self.title} {self.href}"


@dataclass
class Field:
    name: str
    type: str = "text"
    value: str = ""
    placeholder: str = ""


@dataclass
class Button:
    text: str
    type: str = "submit"
    data_url: str = ""       # simulated click target for standalone buttons


@dataclass
class Form:
    action: str
    method: str = "GET"
    fields: list[Field] = field(default_factory=list)
    buttons: list[Button] = field(default_factory=list)

    def descriptor(self) -> str:
        parts = [self.action, self.method]
        parts += [f"{f.name} {f.type} {f.placeholder}" for f in self.fields]
        parts += [b.text for b in self.buttons]
        return " ".join(parts)

    @property
    def field_names(self) -> list[str]:
        return [f.name for f in self.fields]


@dataclass
class Page:
    url: str
    title: str = ""
    headings: list[str] = field(default_factory=list)
    paragraphs: list[str] = field(default_factory=list)
    links: list[Link] = field(default_factory=list)
    forms: list[Form] = field(default_factory=list)
    buttons: list[Button] = field(default_factory=list)  # outside any form

    @property
    def text(self) -> str:
        return "\n".join(self.paragraphs)


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


class _PageParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title = ""
        self.headings: list[str] = []
        self.paragraphs: list[str] = []
        self.links: list[Link] = []
        self.forms: list[Form] = []
        self.buttons: list[Button] = []
        self._capture: list[tuple[str, list[str]]] = []  # (kind, chunks)
        self._link: Link | None = None
        self._form: Form | None = None
        self._button: Button | None = None
        self._skip = 0  # inside script/style

    # -- helpers ---------------------------------------------------------
    def _push(self, kind: str) -> None:
        self._capture.append((kind, []))

    def _pop(self, kind: str) -> str:
        for i in range(len(self._capture) - 1, -1, -1):
            if self._capture[i][0] == kind:
                _, chunks = self._capture.pop(i)
                return _clean("".join(chunks))
        return ""

    # -- HTMLParser hooks ------------------------------------------------
    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k: (v or "") for k, v in attrs}
        if tag in ("script", "style"):
            self._skip += 1
        elif tag == "title":
            self._push("title")
        elif tag in ("h1", "h2", "h3"):
            self._push("heading")
        elif tag in ("p", "li"):
            self._push("paragraph")
        elif tag == "a" and a.get("href"):
            self._link = Link(text="", href=a["href"],
                              title=a.get("title") or a.get("aria-label", ""))
            self._push("link")
        elif tag == "form":
            self._form = Form(action=a.get("action", ""),
                              method=(a.get("method") or "GET").upper())
        elif tag in ("input", "select", "textarea"):
            name = a.get("name") or a.get("id", "")
            if name and self._form is not None:
                self._form.fields.append(Field(
                    name=name, type=(a.get("type") or "text").lower(),
                    value=a.get("value", ""), placeholder=a.get("placeholder", "")))
            if tag == "textarea":
                self._push("ignore")
        elif tag == "button":
            self._button = Button(text="", type=(a.get("type") or "submit").lower(),
                                  data_url=a.get("data-url", ""))
            self._push("button")

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style"):
            self._skip = max(0, self._skip - 1)
        elif tag == "title":
            self.title = self._pop("title")
        elif tag in ("h1", "h2", "h3"):
            text = self._pop("heading")
            if text:
                self.headings.append(text)
        elif tag in ("p", "li"):
            text = self._pop("paragraph")
            if text:
                self.paragraphs.append(text)
        elif tag == "a" and self._link is not None:
            self._link.text = self._pop("link")
            self.links.append(self._link)
            self._link = None
        elif tag == "form" and self._form is not None:
            self.forms.append(self._form)
            self._form = None
        elif tag == "button" and self._button is not None:
            self._button.text = self._pop("button")
            if self._form is not None:
                self._form.buttons.append(self._button)
            else:
                self.buttons.append(self._button)
            self._button = None
        elif tag == "textarea":
            self._pop("ignore")

    def handle_data(self, data: str) -> None:
        if self._skip:
            return
        for _, chunks in self._capture:
            chunks.append(data)


def parse_page(url: str, html: str) -> Page:
    """Parse an HTML string into a Page. Malformed HTML is tolerated."""
    parser = _PageParser()
    parser.feed(html or "")
    parser.close()
    # Flush anything left open by malformed markup.
    if parser._link is not None:
        parser._link.text = parser._pop("link")
        parser.links.append(parser._link)
    if parser._form is not None:
        parser.forms.append(parser._form)
    return Page(url=url, title=parser.title, headings=parser.headings,
                paragraphs=parser.paragraphs, links=parser.links,
                forms=parser.forms, buttons=parser.buttons)


def resolve_url(base: str, href: str) -> str:
    """Resolve href against base; drop the fragment, keep the query."""
    joined = urljoin(base, href)
    parts = urlparse(joined)
    return urlunparse(parts._replace(fragment=""))


def host_of(url: str) -> str:
    return (urlparse(url).hostname or "").lower()
