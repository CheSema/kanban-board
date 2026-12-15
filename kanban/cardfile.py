"""Card file format: TOML front matter between '+++' lines, then the Markdown body."""
import tomllib
from dataclasses import fields

from kanban.model import Card, CardError, SessionLink, validate

_DELIM = "+++"
_REQUIRED = ("title", "kind", "stage", "priority", "dir", "links", "created", "updated")
_TOP_KEYS = [f.name for f in fields(Card) if f.name not in ("id", "body", "sessions")]
_SESSION_KEYS = ("id", "title", "role", "current", "linked")


def _toml_str(value: str) -> str:
    out = ['"']
    for ch in value:
        if ch == "\\":
            out.append("\\\\")
        elif ch == '"':
            out.append('\\"')
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\t":
            out.append("\\t")
        elif ch == "\r":
            out.append("\\r")
        elif ord(ch) < 0x20 or ord(ch) == 0x7F:
            out.append(f"\\u{ord(ch):04X}")
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


def _toml_value(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return _toml_str(value)
    if isinstance(value, list):
        if not value:
            return "[]"
        return "[\n" + "".join(f"  {_toml_str(v)},\n" for v in value) + "]"
    raise TypeError(f"cannot write {type(value).__name__} to a card")


def serialize(card: Card) -> str:
    lines = [_DELIM]
    for name in _TOP_KEYS:
        value = getattr(card, name)
        if value is None:
            continue
        lines.append(f"{name} = {_toml_value(value)}")
    for s in card.sessions:
        lines.append("")
        lines.append("[[sessions]]")
        for name in _SESSION_KEYS:
            lines.append(f"{name} = {_toml_value(getattr(s, name))}")
    lines.append(_DELIM)
    return "\n".join(lines) + "\n" + card.body


def _expect(card_id: str, name: str, value, kind):
    if not isinstance(value, kind):
        raise CardError(card_id, f"{name} must be {kind.__name__}, got {type(value).__name__}")
    return value


def parse(text: str, card_id: str) -> Card:
    if not text.startswith(_DELIM + "\n"):
        raise CardError(card_id, "card file must start with a '+++' line")
    end = text.find("\n" + _DELIM + "\n", len(_DELIM))
    if end < 0:
        if text.endswith("\n" + _DELIM):
            end = len(text) - len(_DELIM) - 1
        else:
            raise CardError(card_id, "closing '+++' line not found")
    header = text[len(_DELIM) + 1:end + 1]
    body = text[end + len(_DELIM) + 2:]
    try:
        data = tomllib.loads(header)
    except tomllib.TOMLDecodeError as e:
        raise CardError(card_id, f"bad TOML in front matter: {e}") from None
    unknown = set(data) - set(_TOP_KEYS) - {"sessions"}
    if unknown:
        raise CardError(card_id, f"unknown fields: {', '.join(sorted(unknown))}")
    missing = [k for k in _REQUIRED if k not in data]
    if missing:
        raise CardError(card_id, f"missing fields: {', '.join(missing)}")
    values = {}
    for name in _TOP_KEYS:
        if name not in data:
            continue
        if name == "links":
            links = _expect(card_id, name, data[name], list)
            for v in links:
                _expect(card_id, "links item", v, str)
            values[name] = links
        else:
            values[name] = _expect(card_id, name, data[name], str)
    sessions = []
    for raw in _expect(card_id, "sessions", data.get("sessions", []), list):
        _expect(card_id, "sessions item", raw, dict)
        extra = set(raw) - set(_SESSION_KEYS)
        if extra:
            raise CardError(card_id, f"unknown session fields: {', '.join(sorted(extra))}")
        try:
            sessions.append(SessionLink(
                id=_expect(card_id, "session id", raw["id"], str),
                title=_expect(card_id, "session title", raw["title"], str),
                role=_expect(card_id, "session role", raw["role"], str),
                current=_expect(card_id, "session current", raw.get("current", True), bool),
                linked=_expect(card_id, "session linked", raw.get("linked", ""), str),
            ))
        except KeyError as e:
            raise CardError(card_id, f"session misses field {e.args[0]}") from None
    card = Card(id=card_id, sessions=sessions, body=body, **values)
    validate(card)
    return card
