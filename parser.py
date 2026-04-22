import re

_NUM = r"[-+]?\d*\.?\d+"


def _find_pair(lines: list[str]) -> str | None:
    if not lines:
        return None
    first = lines[0].strip()
    if not first:
        return None
    token = re.split(r"[\s/:]+", first, maxsplit=1)[0].strip()
    token = re.sub(r"[^A-Za-z0-9]", "", token).upper()
    if not token or not re.match(r"^[A-Z0-9]{2,15}$", token):
        return None
    if "/" in first:
        after_slash = first.split("/", 1)[1]
        quote_match = re.match(r"([A-Za-z]+)", after_slash.strip())
        quote = quote_match.group(1).upper() if quote_match else "USDT"
    else:
        quote = "USDT"
    return f"{token}/{quote}"


def _find_direction(text: str) -> str | None:
    lower = text.lower()
    if re.search(r"\b(sell\s+short|short)\b", lower):
        return "SHORT"
    if re.search(r"\b(buy\s+long|long|buy)\b", lower):
        return "LONG"
    return None


def _find_entry(text: str) -> tuple[str, float | None]:
    m = re.search(
        rf"entry\s*[:\-]?\s*market\s*[-\u2013]?\s*({_NUM})?",
        text,
        re.IGNORECASE,
    )
    if m:
        price = float(m.group(1)) if m.group(1) else None
        return "MARKET", price
    m = re.search(rf"entry\s*[:\-]?\s*({_NUM})", text, re.IGNORECASE)
    if m:
        return "LIMIT", float(m.group(1))
    if re.search(r"entry\s*[:\-]?\s*market", text, re.IGNORECASE):
        return "MARKET", None
    return "LIMIT", None


def _find_leverage(text: str) -> int | None:
    m = re.search(rf"leverage\s*[:\-]?\s*({_NUM})\s*x", text, re.IGNORECASE)
    if m:
        return int(float(m.group(1)))
    m = re.search(rf"({_NUM})\s*x\s+leverage", text, re.IGNORECASE)
    if m:
        return int(float(m.group(1)))
    return None


def _find_take_profits(text: str) -> list[dict]:
    tps: list[dict] = []
    for match in re.finditer(
        rf"tp\s*(\d+)\s*[:\-]?\s*({_NUM})\s*(%)?",
        text,
        re.IGNORECASE,
    ):
        idx = int(match.group(1))
        value = float(match.group(2))
        is_pct = match.group(3) == "%"
        entry = {"label": f"TP{idx}"}
        if is_pct:
            entry["pct"] = value
            entry["price"] = None
        else:
            entry["pct"] = None
            entry["price"] = value
        tps.append((idx, entry))
    tps.sort(key=lambda t: t[0])
    return [e for _, e in tps]


def _find_stop_loss(text: str) -> float | None:
    m = re.search(
        rf"stop\s*loss\s*[:\-]?\s*({_NUM})",
        text,
        re.IGNORECASE,
    )
    if m:
        return float(m.group(1))
    m = re.search(r"stop\s*loss\s*[:\-]?\s*\n+\s*(" + _NUM + r")", text, re.IGNORECASE)
    if m:
        return float(m.group(1))
    m = re.search(rf"\bsl\s*[:\-]?\s*({_NUM})", text, re.IGNORECASE)
    if m:
        return float(m.group(1))
    return None


def _find_risk_pct(text: str) -> float | None:
    m = re.search(
        rf"use\s+only\s+({_NUM})\s*%\s+of\s+(your\s+)?capital",
        text,
        re.IGNORECASE,
    )
    if m:
        return float(m.group(1))
    m = re.search(rf"risk\s*[:\-]?\s*({_NUM})\s*%", text, re.IGNORECASE)
    if m:
        return float(m.group(1))
    return None


def parse_signal(text: str) -> dict | None:
    if not text or not isinstance(text, str):
        return None

    lines = [ln for ln in text.splitlines() if ln.strip()]
    pair = _find_pair(lines)
    direction = _find_direction(text)
    entry_type, entry = _find_entry(text)
    leverage = _find_leverage(text)
    take_profits = _find_take_profits(text)
    stop_loss = _find_stop_loss(text)
    risk_pct = _find_risk_pct(text)

    if pair is None or direction is None or stop_loss is None:
        return None
    if entry is None and entry_type != "MARKET":
        return None
    if entry is None and not take_profits:
        return None

    return {
        "pair": pair,
        "direction": direction,
        "entry_type": entry_type,
        "entry": entry,
        "leverage": leverage if leverage is not None else 1,
        "take_profits": take_profits,
        "stop_loss": stop_loss,
        "risk_pct": risk_pct,
        "raw": text,
    }
