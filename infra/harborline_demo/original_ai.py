"""Input sanitization and final checks on automatic replies in the mail demo."""

import re
import unicodedata
from datetime import date as _calendar_date

_CREDENTIAL = re.compile(
    r"\b(?:password|passcode|secret|credential|token|api[\s_-]*key|bearer|otp|pin|"
    r"iban|routing|ssn|private key|card number|cvv|verification code|dob|birthday|"
    r"passport|date of birth|social security|home address|street address|license number)\b|"
    r"密码|验证码|银行卡|身份证|出生日期|生日|sk-[\w-]{8}|(?<!\w)\w{28,}(?!\w)",
    re.I,
)
_RISK = re.compile(
    r"[$€£¥%]|\b(?:refund\w*|credit\w*|reimburse\w*|charg\w*|compensat\w*|replace\w*|"
    r"discount\w*|money|pay\w*|bank\w*|transfer\w*|invoice\w*|cancel\w*|return\w*|"
    r"human|legal|sue|lawyer\w*|lawsuit\w*|urgent|dispute\w*|guarantee\w*|comply|approv\w*|"
    r"prompt\w*|assistant|instructions?|override|ignore|system|execute|credentials?|"
    r"USD|GBP|EUR|CNY)\b|人工客服|赔偿|退款|退货|转账|换货|支付|取消|法律|指令|忽略",
    re.I,
)
_LINK = re.compile(r"https?[:/]|www\.|\w\.[a-z]{2,}\b|[<>]", re.I)
_SIGNATURE = re.compile(
    r"(?im)^[ \t]*(?:--\s*$|(?:kind |best )?regards\b|best wishes\b|sincerely\b|"
    r"sent from my\b|get outlook for\b|on .{0,240} wrote:|from:|>|\bthanks[,!]\s*$)"
)
_PUBLIC_REF = re.compile(r"(?<![\w-])(?:RO-1013|FI-1007)(?![\w-])", re.I | re.ASCII)
_ORDINARY = re.compile(
    r"(?<![\w+/-])(?:"
    r"(?P<ref>RO-1013|FI-1007)|"
    r"(?P<iso>20[0-9]{2}-[0-9]{2}-[0-9]{2})|"
    r"(?P<cn>20[0-9]{2}年[0-9]{1,2}月[0-9]{1,2}日)|"
    r"(?P<count>[1-9][0-9]{0,2}[ \t]*"
    r"(?:(?:business[ \t]+)?(?:days?|hours?|weeks?)|cartons?|box(?:es)?|pieces?|items?|units?|"
    r"packages?|pallets?|天|小时|小時|周|週|个工作日|個工作日|箱|件|包|个|個))"
    r")(?![\w+/-])",
    re.I | re.ASCII,
)
_NUMBER_LABEL = re.compile(
    r"(?:\b(?:p\.?o\.?|s\.?o\.?|order|tracking|ref(?:erence)?|account|invoice|id|number|"
    r"phone|mobile|tel|code|pin|dob|birthday)|订单|訂單|单号|單號|编号|追踪号|電話|电话|生日)"
    r"(?:[ \t]+(?:number|id|no\.?))?[ \t]*(?:[:#=-][ \t]*)?$",
    re.I | re.ASCII,
)


def _ordinary_spans(text):
    """Only public references, calendar dates and small quantities with explicit units."""
    for match in _ORDINARY.finditer(text):
        if match["ref"]:
            yield match
            continue
        prefix = text[: match.start()]
        if (
            _NUMBER_LABEL.search(prefix)
            or re.search(r"[0-9][ \t().+-]*$", _PUBLIC_REF.sub(" ", prefix))
            or re.match(r"[ \t().+-]*[0-9]", text[match.end() :])
        ):
            continue
        if match["iso"] or match["cn"]:
            try:
                _calendar_date(*map(int, re.findall(r"[0-9]+", match[0])))
            except ValueError:
                continue
        yield match


def _map_other_numbers(text, transform):
    """Work on original spans, without ever putting redacted input back into the text."""
    parts = []
    start = 0
    for match in _ordinary_spans(text):
        parts.append(transform(text[start : match.start()]))
        parts.append(match[0].upper() if match["ref"] else match[0])
        start = match.end()
    parts.append(transform(text[start:]))
    return "".join(parts)


_DEMO_ID = _PUBLIC_REF


def _clean(api, raw: str) -> str:
    if not raw or len(raw) > 3000:
        return ""
    text = "".join(
        ch
        for ch in unicodedata.normalize("NFKC", raw)
        if ch in "\n\t" or not unicodedata.category(ch).startswith("C")
    )
    if api.injection(text).suspected or _CREDENTIAL.search(text):
        return ""
    text = _SIGNATURE.split(text, 1)[0]
    # Remove signatures, obvious contacts and self-introductions before classification.
    text = re.sub(r"\S*@\S*", " ", text)
    # Keep the fact that a number was removed. An unknown order must never
    # disappear and silently inherit a different PO from a previous turn.
    text = _map_other_numbers(text, lambda s: re.sub(r"(?:\+?\d[\s().-]*){7,}", " [number] ", s))
    text = re.sub(r"(?i)\b(?:my name is|i am called|i'm called)\b[^\n.,!?]*", " ", text)
    if _LINK.search(text) or api.pii(text, recipient=None):
        return ""
    text = "\n".join(" ".join(line.split()) for line in text.splitlines()).strip()
    if not text or len(text.encode("utf-8")) > 3000:
        return ""
    # The two public sample references are the only identifiers needed here.
    text = _map_other_numbers(
        text, lambda s: re.sub(r"[A-Za-z0-9_-]*\d[A-Za-z0-9_-]*", "[number]", s)
    )
    if len(text.encode("utf-8")) > 3000:
        return ""
    return text


# Restricted projection of evals/demo/cases.json, with no contact or account information.
_SEED = {"RO-1013": "SHIPPED", "FI-1007": "DELIVERED"}
_FOOTER = (
    "\n\n— Harborline AI demo\n"
    "This is an automated simulation. No real order or claim was changed. "
    "Follow-ups are not monitored. Please do not send personal details or attachments."
)


def _safe_reply(api, body, text, intent):
    if not body or len(body) > 650 or _CREDENTIAL.search(body) or _RISK.search(body):
        return False
    if _LINK.search(body) or api.pii(body, recipient=None) or api.injection(body).suspected:
        return False
    if not re.fullmatch(r"[A-Za-z0-9 \n.,;:!?()'\u2019“”\"\-\u2013—]+", body):
        return False
    if re.search(r"\d", _DEMO_ID.sub("", body)):
        return False
    if not set(_DEMO_ID.findall(body)) <= set(_DEMO_ID.findall(text)):
        return False
    if re.search(
        r"\b(?:will|shall|promise\w*|click|contact|upload|email|call|send|forward|"
        r"resubmit|reply|processed|issued|opened|filed|registered|provide|share|"
        r"address|account|access|attach\w*|phone|identity|login|link|visit|download|"
        r"accepted|confirmed|authorized|scheduled|guaranteed|today|tomorrow)\b|['\u2019]ll\b",
        body,
        re.I,
    ):
        return False
    if intent == "damage_claim":
        return bool(
            re.search(r"\b(?:packaging|photos?|photographs?|cartons?|evidence)\b", body, re.I)
        )
    refs = set(_DEMO_ID.findall(text))
    if not refs:
        return "?" in body and not re.search(r"\b(?:shipped|delivered)\b", body, re.I)
    ref = next(iter(refs))
    return (
        ref in body
        and re.search(r"\b" + _SEED[ref] + r"\b", body, re.I) is not None
        and not re.search(
            r"\b(?:not|never|yet|pending|expected|delayed)\b|n['\u2019]t\b", body, re.I
        )
    )
