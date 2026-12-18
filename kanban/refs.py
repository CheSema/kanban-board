"""Short labels for the links of a card."""
import re
from urllib.parse import urlsplit

from kanban import config

_SOURCE_RE = re.compile(r"^(https://github\.com/[^/]+/[^/]+/(?:issues|pull)/\d+)")


def source_label(url: str) -> str:
    """A short name of a source: the reference of a GitHub issue or PR (see config), "Slack", or the host."""
    m = _SOURCE_RE.match(url)
    if m:
        return config.get().ref(m.group(1))
    host = urlsplit(url).hostname or url
    return "Slack" if host == "slack.com" or host.endswith(".slack.com") else host
