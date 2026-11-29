"""Головний шов: один цикл перевірки пошти (вигадана скринька + вигадана модель + демо-база)."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import pytest
from factories import act_fields, ingest_reports, invoice_fields
from fake_llm import FakeLLM

from verifier import demo_data as d
from verifier.cascade import CascadeRoutingSystem
from verifier.fmt import money
from verifier.mail import Labels, MailMessage, MailWatcher, imap_utf7
from verifier.sources import Sources

LABELS = Labels(inbox="На перевірку", ok="Перевірено", bad="Відхилено")


@dataclass
class FakeMailbox:
    messages: list[MailMessage]
    labels: dict[str, set[str]] = field(default_factory=dict)
    replies: list[dict] = field(default_factory=list)

    def fetch_labeled(self, label: str) -> list[MailMessage]:
        return [m for m in self.messages if label in self.labels.get(m.uid, set())]

    def reply(self, msg: MailMessage, subject: str, html: str, attachments: list[tuple[str, bytes]]) -> None:
        self.replies.append({"to": msg.sender, "subject": subject, "html": html, "files": [a[0] for a in attachments],
                             "in_reply_to": msg.message_id})

    def relabel(self, msg: MailMessage, remove: str, add: str) -> None:
        self.labels[msg.uid].discard(remove)
        self.labels[msg.uid].add(add)


def letter(uid: str, subject: str, *files: Path) -> MailMessage:
    return MailMessage(uid=uid, message_id=f"<{uid}@agency>", sender="agency@example.com", subject=subject,
                       attachments=[(f.name, f.read_bytes()) for f in files])


@pytest.fixture()
def env(tmp_path: Path):
    src = Sources(tmp_path / "db.sqlite")
    d.seed_sources(src)
    reports = d.write_reports(tmp_path / "reports")
    docs = d.write_documents(tmp_path / "docs")
    ingest_reports(src, tmp_path, reports)
    return src, tmp_path, docs


def watcher(src, tmp, box, llm):
    return MailWatcher(box, CascadeRoutingSystem(llm, src), LABELS, out_root=tmp / "out", inbox_dir=tmp / "inbox")


def test_google_act_letter_is_approved_and_answered(env):
    src, tmp, docs = env
    box = FakeMailbox([letter("1", "Акт за листопад, Google", docs["act_google"])], {"1": {LABELS.inbox}})
    results = watcher(src, tmp, box, FakeLLM({0: [act_fields(d.ACTS["google"])]})).poll_once()
    assert len(results) == 1
    assert box.labels["1"] == {LABELS.ok}
    r = box.replies[0]
    assert r["to"] == "agency@example.com" and r["in_reply_to"] == "<1@agency>"
    assert r["subject"].startswith("Re: ") and "ЗАТВЕРДЖЕНО" in r["html"]
    assert r["files"] and r["files"][0].endswith(".html")
    assert src.registry_doc("act", "АКТ-2611-01")["status"] == "APPROVED"
    assert any((tmp / "out").glob("*/protocol.html"))


def test_invoice_letter_after_approved_act_is_ready_to_pay(env):
    src, tmp, docs = env
    box = FakeMailbox([letter("1", "Акт Google", docs["act_google"]),
                       letter("2", "Рахунок Google", docs["invoice_google"])], {"1": {LABELS.inbox}, "2": set()})
    llm = FakeLLM({0: [act_fields(d.ACTS["google"]), invoice_fields(d.ACTS["google"], "РАХ-2611-01")]})
    w = watcher(src, tmp, box, llm)
    w.poll_once()
    box.labels["2"].add(LABELS.inbox)          # користувач ставить мітку на другий лист
    w.poll_once()
    assert box.labels["2"] == {LABELS.ok}
    assert "ГОТОВО ДО ОПЛАТИ" in box.replies[1]["html"]


def test_meta_overbilled_act_letter_is_rejected_with_reason(env):
    src, tmp, docs = env
    spec = d.ACTS["meta"]
    box = FakeMailbox([letter("3", "Акт Meta", docs["act_meta_scan"])], {"3": {LABELS.inbox}})
    llm = FakeLLM({0: [{"doc_type": "act"}, act_fields(spec)],
                   2: [{"fields": {"media_spend": spec.media_spend, "media_spend_orig": spec.media_spend_orig}}]})
    watcher(src, tmp, box, llm).poll_once()
    assert box.labels["3"] == {LABELS.bad}
    html = box.replies[0]["html"]
    assert "ВІДХИЛЕНО" in html and "3 000,00" in html and money(spec.media_spend) in html


def test_letter_with_several_attachments_rejected_if_any_document_rejected(env):
    src, tmp, docs = env
    spec_r = d.ACTS["reddit"]
    box = FakeMailbox([letter("4", "Документи Reddit", docs["act_reddit"], docs["invoice_reddit_fake_iban"])],
                      {"4": {LABELS.inbox}})
    llm = FakeLLM({0: [act_fields(spec_r), invoice_fields(spec_r, "РАХ-2611-03", iban=d.FAKE_IBAN)],
                   2: [{"fields": {"executor_iban": d.FAKE_IBAN}}]})
    results = watcher(src, tmp, box, llm).poll_once()
    assert len(results[0].documents) == 2
    assert box.labels["4"] == {LABELS.bad}
    assert len(box.replies) == 1 and len(box.replies[0]["files"]) == 2
    assert "ЗАТВЕРДЖЕНО" in box.replies[0]["html"] and "IBAN" in box.replies[0]["html"]


def test_processed_letter_is_not_processed_again(env):
    src, tmp, docs = env
    box = FakeMailbox([letter("1", "Акт Google", docs["act_google"])], {"1": {LABELS.inbox}})
    w = watcher(src, tmp, box, FakeLLM({0: [act_fields(d.ACTS["google"])]}))
    w.poll_once()
    assert w.poll_once() == []
    assert len(box.replies) == 1


def test_label_names_are_encoded_for_gmail_imap():
    assert imap_utf7("На") == "&BB0EMA-"
    assert imap_utf7("Inbox") == "Inbox"


def test_retry_after_model_failure_does_not_reject_already_checked_document(env):
    import httpx
    src, tmp, docs = env
    spec = d.ACTS["google"]

    class FailsOnSecond(FakeLLM):
        def complete(self, tier, *a, **k):
            if len(self.calls) == 1:
                self.calls.append((tier.tier, "fail"))
                raise httpx.ReadTimeout("timeout")
            return super().complete(tier, *a, **k)

    box = FakeMailbox([letter("5", "Акт і рахунок Google", docs["act_google"], docs["invoice_google"])],
                      {"5": {LABELS.inbox}})
    w = watcher(src, tmp, box, FailsOnSecond({0: [act_fields(spec)]}))
    assert w.poll_once() == []
    assert box.labels["5"] == {LABELS.inbox} and box.replies == []      # мітку не змінено — буде повтор
    w.cascade.llm = FakeLLM({0: [invoice_fields(spec, "РАХ-2611-01")]})  # мережа відновилась
    results = w.poll_once()
    assert box.labels["5"] == {LABELS.ok}, box.replies
    assert [e.decision.value for e, _ in results[0].documents] == ["APPROVED", "READY_TO_PAY"]


def test_broken_attachment_does_not_stop_the_watcher(env):
    src, tmp, docs = env
    broken = MailMessage(uid="6", message_id="<6@agency>", sender="agency@example.com", subject="Акт",
                         attachments=[("акт.pdf", b"not a pdf")])
    box = FakeMailbox([broken, letter("7", "Акт Google", docs["act_google"])], {"6": {LABELS.inbox},
                                                                               "7": {LABELS.inbox}})
    results = watcher(src, tmp, box, FakeLLM({0: [act_fields(d.ACTS["google"])]})).poll_once()
    assert box.labels["6"] == {LABELS.bad} and "не вдалося прочитати" in box.replies[0]["html"]
    assert box.labels["7"] == {LABELS.ok} and len(results) == 2


def test_images_in_signature_are_not_checked_as_documents(env):
    src, tmp, docs = env
    msg = letter("8", "Re: Акт Google", docs["act_google"])
    msg.attachments.append(("logo.png", b"\x89PNG..."))
    box = FakeMailbox([msg], {"8": {LABELS.inbox}})
    results = watcher(src, tmp, box, FakeLLM({0: [act_fields(d.ACTS["google"])]})).poll_once()
    assert len(results[0].documents) == 1
    assert box.replies[0]["subject"] == "Re: Акт Google"


def test_same_file_in_a_new_letter_is_checked_again(env):
    src, tmp, docs = env
    spec = d.ACTS["google"]
    box = FakeMailbox([letter("1", "Акт Google", docs["act_google"])], {"1": {LABELS.inbox}})
    llm = FakeLLM({0: [act_fields(spec), act_fields(spec)], 2: [{"fields": {"act_number": spec.number}}]})
    w = watcher(src, tmp, box, llm)
    w.poll_once()
    box.messages.append(letter("9", "Акт Google (повторно)", docs["act_google"]))
    box.labels["9"] = {LABELS.inbox}
    results = w.poll_once()
    assert len(llm.calls) >= 2                                  # конвеєр пройдено заново
    assert results[0].documents[0][0].decision.value == "REJECTED"   # a12: акт уже є в реєстрі


def test_demo_letters_come_from_agency_alias_of_own_mailbox(tmp_path: Path) -> None:
    """Листи для демо кладуться у власну скриньку: «агенція» — це псевдонім +agency, тож відповідь
    з протоколом теж повертається у власну скриньку і нікуди назовні не йде."""
    from verifier.mail import agency_alias, demo_letters
    docs = d.write_documents(tmp_path)
    letters = demo_letters("dmytro@example.com", tmp_path)
    assert agency_alias("dmytro@example.com") == "dmytro+agency@example.com"
    assert [m["Subject"] for m in letters] == ["Акт за листопад — Google Ads", "Рахунок за листопад — Google Ads",
                                               "Акт за листопад — Meta Ads"]
    for m in letters:
        assert "dmytro+agency@example.com" in m["From"] and "Діджитал Хвиля" in str(m["From"])
        assert m["To"] == "dmytro@example.com"
    names = [[p.get_filename() for p in m.iter_attachments()] for m in letters]
    assert names == [[docs["act_google"].name], [docs["invoice_google"].name], [docs["act_meta_scan"].name]]
