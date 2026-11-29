"""Перевірка пошти: лист із міткою «На перевірку» → документи → протокол у відповідь → нова мітка.

Цикл опитування (`MailWatcher.poll_once`) не знає, яка саме пошта за ним стоїть: він працює
з будь-якою скринькою, що вміє знайти листи з міткою, відповісти й змінити мітки (`Mailbox`).
`GmailMailbox` — реалізація для Gmail через IMAP/SMTP і пароль застосунку.
"""
from __future__ import annotations

import base64
import email
import email.utils
import hashlib
import html as htmllib
import imaplib
import os
import re
import smtplib
import time
from dataclasses import dataclass, field
from email.header import decode_header, make_header
from email.message import EmailMessage
from pathlib import Path
from typing import Protocol

from .cascade import CascadeRoutingSystem
from .llm import ModelCallError
from .models import DOC_TYPE_UA, ERROR_ORIGIN_UA, Decision, ReportEntity, decision_label
from .pipeline import process_file


@dataclass(frozen=True)
class Labels:
    inbox: str = "На перевірку"
    ok: str = "Перевірено"
    bad: str = "Відхилено"

    @classmethod
    def from_env(cls) -> Labels:
        d = cls()
        return cls(inbox=os.getenv("GMAIL_LABEL_IN", d.inbox), ok=os.getenv("GMAIL_LABEL_OK", d.ok),
                   bad=os.getenv("GMAIL_LABEL_BAD", d.bad))


Attachment = tuple[str, bytes]
Checked = tuple[ReportEntity, Path]


@dataclass
class MailMessage:
    uid: str
    message_id: str
    sender: str
    subject: str
    attachments: list[Attachment] = field(default_factory=list)


class Mailbox(Protocol):
    def fetch_labeled(self, label: str) -> list[MailMessage]: ...
    def reply(self, msg: MailMessage, subject: str, html: str, attachments: list[Attachment]) -> None: ...
    def relabel(self, msg: MailMessage, remove: str, add: str) -> None: ...


@dataclass
class LetterResult:
    message: MailMessage
    documents: list[Checked]
    unreadable: list[tuple[str, str]]   # (вкладення, причина)
    rejected: bool


# Документи, які надсилає агенція. Картинки (логотип у підписі) свідомо не перевіряються.
MAIL_FORMATS = (".pdf", ".csv", ".xlsx", ".xlsm")


class MailWatcher:
    def __init__(self, mailbox: Mailbox, cascade: CascadeRoutingSystem, labels: Labels,
                 out_root: Path, inbox_dir: Path):
        self.mailbox = mailbox
        self.cascade = cascade
        self.labels = labels
        self.out_root = Path(out_root)
        self.inbox_dir = Path(inbox_dir)
        # результати вкладень листів, які ще не завершено (повтор після збою моделі): (лист, SHA-256 файлу)
        self._done: dict[tuple[str, str], Checked] = {}

    def _say(self, msg: str) -> None:
        self.cascade.report("mail", msg, {})

    def poll_once(self) -> list[LetterResult]:
        results = []
        for msg in self.mailbox.fetch_labeled(self.labels.inbox):
            files = [(n, b) for n, b in msg.attachments if n.lower().endswith(MAIL_FORMATS)]
            self._say(f"Новий лист від {msg.sender}: «{msg.subject}» · документів: {len(files)}")
            docs: list[Checked] = []
            unreadable: list[tuple[str, str]] = []
            try:
                for name, data in files:
                    try:
                        docs.append(self._check(msg, name, data))
                    except ModelCallError:
                        raise
                    except Exception as exc:  # noqa: BLE001 — бите або нечитабельне вкладення — лист відхиляємо з поясненням
                        unreadable.append((name, str(exc)))
                        self._say(f"Вкладення «{name}» не вдалося прочитати: {exc}")
            except ModelCallError as exc:  # мітку не змінюємо: лист буде перевірено в наступному циклі
                self._say(f"Лист «{msg.subject}» не перевірено через збій моделі: {exc}. Повтор у наступному циклі")
                continue
            rejected = bool(unreadable) or not docs or any(e.decision == Decision.REJECTED for e, _ in docs)
            target = self.labels.bad if rejected else self.labels.ok
            # спершу мітка, потім відповідь: збій відповіді не призведе до повторної перевірки і дубля відповіді
            self.mailbox.relabel(msg, self.labels.inbox, target)
            subject = msg.subject if msg.subject.lower().startswith("re:") else f"Re: {msg.subject}"
            self.mailbox.reply(msg, subject, reply_html(msg, docs, unreadable),
                               [(f"Протокол_{Path(e.source_file).stem}.html", (out / "protocol.html").read_bytes())
                                for e, out in docs])
            self._say(f"Мітка «{target}» · відповідь із протоколом надіслано")
            results.append(LetterResult(msg, docs, unreadable, rejected))
        return results

    def _check(self, msg: MailMessage, name: str, data: bytes) -> Checked:
        key = (msg.message_id or msg.uid, hashlib.sha256(data).hexdigest())
        if key in self._done:  # повтор листа після збою: це вкладення вже перевірено в попередньому циклі
            self._say(f"«{name}» уже перевірено в попередній спробі — використовую готовий протокол")
            return self._done[key]
        folder = self.inbox_dir / f"{time.strftime('%Y%m%d-%H%M%S')}-{msg.uid}"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / Path(name).name
        path.write_bytes(data)
        self._say(f"Вкладення «{path.name}» вилучено → перевірка")
        self._done[key] = process_file(self.cascade, path, self.out_root, source_email=msg.sender,
                                       source_subject=msg.subject)
        return self._done[key]

    def watch(self, every: float = 15.0) -> None:
        self._say(f"Стежу за міткою «{self.labels.inbox}» кожні {every:.0f} с. Зупинити: Ctrl+C")
        while True:
            try:
                self.poll_once()
            except Exception as exc:  # noqa: BLE001 — мережа, IMAP — пробуємо знову в наступному циклі
                self._say(f"Пошта тимчасово недоступна: {exc}. Повтор через {every:.0f} с")
            time.sleep(every)


def reply_html(msg: MailMessage, docs: list[Checked], unreadable: list[tuple[str, str]]) -> str:
    rows = []
    for e, _ in docs:
        problems = e.dag.critical_failures + e.dag.warnings
        details = "".join(f"<li>{htmllib.escape(r.message)}</li>" for r in problems) or "<li>Розбіжностей немає.</li>"
        if e.error_origin:
            details += f"<li>{htmllib.escape(ERROR_ORIGIN_UA[e.error_origin])}</li>"
        rows.append(f"<h3>{htmllib.escape(e.source_file)} — {DOC_TYPE_UA[e.doc_type]}: "
                    f"<b>{decision_label(e.decision, e.doc_type)}</b></h3><ul>{details}</ul>")
    for name, why in unreadable:
        rows.append(f"<h3>{htmllib.escape(name)}: <b>ВІДХИЛЕНО</b></h3>"
                    f"<ul><li>Вкладення не вдалося прочитати: {htmllib.escape(why)}</li></ul>")
    formats = ", ".join(f.lstrip(".").upper() for f in MAIL_FORMATS)
    body = "".join(rows) or f"<p>У листі немає документів підтримуваного формату ({formats}).</p>"
    return (f"<div style='font-family:Arial,sans-serif'><p>Добрий день!</p>"
            f"<p>Документи з листа «{htmllib.escape(msg.subject)}» перевірено автоматично.</p>{body}"
            f"<p>Повні протоколи перевірки — у вкладеннях.</p>"
            f"<p style='color:#666;font-size:12px'>Модуль автоматичної верифікації звітності</p></div>")


# --------------------------------------------------------------------------- Gmail
def imap_utf7(s: str) -> str:
    """Назва мітки Gmail у modified UTF-7 (RFC 3501), як її вимагає IMAP для не-ASCII."""
    out, buf = [], ""

    def flush() -> None:
        nonlocal buf
        if buf:
            b64 = base64.b64encode(buf.encode("utf-16-be")).decode().rstrip("=").replace("/", ",")
            out.append(f"&{b64}-")
            buf = ""

    for ch in s:
        if 0x20 <= ord(ch) <= 0x7E:
            flush()
            out.append("&-" if ch == "&" else ch)
        else:
            buf += ch
    flush()
    return "".join(out)


AGENCY_NAME = "ТОВ «Діджитал Хвиля»"
DEMO_LETTERS = [("Акт за листопад — Google Ads", "Акт_АКТ-2611-01_Google.pdf"),
                ("Рахунок за листопад — Google Ads", "Рахунок_РАХ-2611-01_Google.pdf"),
                ("Акт за листопад — Meta Ads", "Акт_АКТ-2611-02_Meta_скан.pdf")]


def agency_alias(address: str) -> str:
    """Псевдонім власної скриньки (user+agency@…): Gmail доставляє на нього у ту саму скриньку."""
    local, _, domain = address.partition("@")
    return f"{local}+agency@{domain}"


def demo_letters(address: str, attachments_dir: Path) -> list[EmailMessage]:
    """Три листи «від агенції» для демо. Кладуться у «Вхідні» через IMAP APPEND, а не надсилаються."""
    out = []
    for subject, filename in DEMO_LETTERS:
        em = EmailMessage()
        em["From"] = email.utils.formataddr((AGENCY_NAME, agency_alias(address)))
        em["To"], em["Subject"] = address, subject
        em["Date"] = email.utils.formatdate(localtime=True)
        em["Message-ID"] = email.utils.make_msgid(domain="agency.demo")
        em.set_content(f"Добрий день!\n\nНадсилаємо документ: {filename}.\n\nЗ повагою,\n{AGENCY_NAME}")
        em.add_attachment((attachments_dir / filename).read_bytes(), maintype="application", subtype="pdf",
                          filename=filename)
        out.append(em)
    return out


def _decode(value: str | None) -> str:
    return str(make_header(decode_header(value))) if value else ""


class GmailMailbox:
    def __init__(self, address: str, app_password: str):
        self.address = address
        self.password = app_password

    def _imap(self) -> imaplib.IMAP4_SSL:
        m = imaplib.IMAP4_SSL("imap.gmail.com")
        m.login(self.address, self.password)
        return m

    def fetch_labeled(self, label: str) -> list[MailMessage]:
        m = self._imap()
        try:
            status, _ = m.select(f'"{imap_utf7(label)}"')
            if status != "OK":
                raise RuntimeError(f"мітку «{label}» не знайдено в Gmail")
            _, data = m.uid("SEARCH", "ALL")
            out = []
            for uid in data[0].split():
                _, parts = m.uid("FETCH", uid, "(BODY.PEEK[])")  # PEEK: не позначати прочитаним
                raw = next(p[1] for p in parts if isinstance(p, tuple))
                msg = email.message_from_bytes(raw)
                files: list[tuple[str, bytes]] = []
                for p in msg.walk():
                    payload = p.get_payload(decode=True)
                    if p.get_filename() and isinstance(payload, bytes):
                        files.append((_decode(p.get_filename()), payload))
                sender = email.utils.parseaddr(str(msg.get("Reply-To") or msg.get("From") or ""))[1]
                out.append(MailMessage(uid=uid.decode(), message_id=msg.get("Message-ID", ""), sender=sender,
                                       subject=_decode(msg.get("Subject")), attachments=files))
            return out
        finally:
            m.logout()

    def stage(self, letters: list[EmailMessage]) -> None:
        """Покласти листи у «Вхідні» (IMAP APPEND) — без надсилання через SMTP."""
        m = self._imap()
        try:
            for em in letters:
                status, _ = m.append("INBOX", None, imaplib.Time2Internaldate(time.time()), em.as_bytes())
                if status != "OK":
                    raise RuntimeError(f"не вдалося покласти лист «{em['Subject']}» у «Вхідні»")
        finally:
            m.logout()

    def relabel(self, msg: MailMessage, remove: str, add: str) -> None:
        m = self._imap()
        try:
            m.select(f'"{imap_utf7(remove)}"')
            status, _ = m.uid("STORE", msg.uid, "+X-GM-LABELS", f'("{imap_utf7(add)}")')
            if status != "OK":  # без нової мітки старої не знімаємо — інакше лист можна загубити
                raise RuntimeError(f"не вдалося поставити мітку «{add}»")
            # Gmail не знімає мітку відкритої папки через -X-GM-LABELS (відповідає OK і нічого не робить).
            # Задокументований спосіб: позначити лист видаленим у папці-мітці й виконати UID EXPUNGE —
            # знімається лише ця мітка, сам лист лишається у «Вхідних» і під іншими мітками.
            m.uid("STORE", msg.uid, "+FLAGS", r"(\Deleted)")
            m.uid("EXPUNGE", msg.uid)
        finally:
            m.logout()

    def reply(self, msg: MailMessage, subject: str, html: str, attachments: list[Attachment]) -> None:
        em = EmailMessage()
        em["From"], em["To"], em["Subject"] = self.address, msg.sender, subject
        if msg.message_id:
            em["In-Reply-To"] = em["References"] = msg.message_id
        em.set_content(re.sub(r"<[^>]+>", " ", html))
        em.add_alternative(html, subtype="html")
        for name, data in attachments:
            em.add_attachment(data, maintype="text", subtype="html", filename=name)
        with smtplib.SMTP_SSL("smtp.gmail.com", 465) as s:
            s.login(self.address, self.password)
            s.send_message(em)
