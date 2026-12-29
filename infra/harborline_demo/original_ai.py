"""Input sanitization and final checks on automatic replies in the mail demo."""

import re
import unicodedata

_CREDENTIAL = re.compile(
    r"\b(?:password|passcode|secret|credential|token|api[\s_-]*key|bearer|otp|pin|"
    r"iban|routing|ssn|private key|card number|cvv|verification code|human|"
    r"passport|date of birth|social security|home address|street address|license number)\b|"
    r"密码|验证码|银行卡|身份证|人工客服|sk-[\w-]{8}|(?<!\w)\w{28,}(?!\w)",
    re.I,
)
_RISK = re.compile(
    r"[$€£¥%]|\b(?:refund\w*|credit\w*|reimburse\w*|charg\w*|compensat\w*|replace\w*|"
    r"discount\w*|money|pay\w*|bank\w*|transfer\w*|invoice\w*|cancel\w*|return\w*|"
    r"legal|sue|lawyer\w*|lawsuit\w*|urgent|dispute\w*|guarantee\w*|comply|approv\w*|"
    r"prompt\w*|assistant|instructions?|override|ignore|system|execute|credentials?|"
    r"USD|GBP|EUR|CNY)\b|赔偿|退款|退货|转账|换货|支付|取消|法律|指令|忽略",
    re.I,
)
_LINK = re.compile(r"https?[:/]|www\.|\w\.[a-z]{2,}\b|[<>]", re.I)
_SIGNATURE = re.compile(
    r"(?im)^[ \t]*(?:--\s*$|(?:kind |best )?regards\b|best wishes\b|sincerely\b|"
    r"sent from my\b|get outlook for\b|on .{0,240} wrote:|from:|>|\bthanks[,!]\s*$)"
)
_DEMO_ID = re.compile(r"\b(?:FI-1007|RO-1013)\b", re.I)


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
    text = re.sub(r"\S*@\S*|(?:\+?\d[\s().-]*){7,}", " ", text)
    text = re.sub(r"(?i)\b(?:my name is|i am called|i'm called)\b[^\n.,!?]*", " ", text)
    if _LINK.search(text) or api.pii(text, recipient=None):
        return ""
    text = "\n".join(" ".join(line.split()) for line in text.splitlines()).strip()
    if not text or len(text.encode("utf-8")) > 3000:
        return ""
    # The two public sample references are the only identifiers needed here.
    text = re.sub(
        r"(?i)\b(?:RO-1013|FI-1007)\b|[\w-]*\d[\w-]*",
        lambda match: match[0].upper() if _DEMO_ID.fullmatch(match[0]) else "[number]",
        text,
    )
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
