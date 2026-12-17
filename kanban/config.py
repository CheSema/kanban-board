"""What is specific to the user's organisation: repositories, labels, branch patterns, folders.

It lives in the local file <board>/config.json, not in this repository; without the file the board
uses generic defaults. All keys are optional:

  owner            GitHub owner the intake and the review search look in ("" : everywhere)
  default_repo     "owner/name": a bare "#N" in a text is a PR or issue of this repository
  repos            {"owner/name": {"prefix": card id prefix, "label": short reference with {n},
                                   "kind": kind of cards from its issues, "security": its issues can be security issues}}
  security_title   regex: a title that marks a security issue (the match is cut from the card title)
  security_labels  labels of security issues and PRs; not_security_label: a label that takes the mark back
  crash_labels     labels of crash issues
  sync_head        regex with one group: the head branch of a PR in sync_repo that carries PR <group> of default_repo
  backport_head    regex with three groups (backport or cherrypick, release, PR number): head branches of backports
  bots             accounts that review as bots but that GitHub does not mark as bots
  ci_reports       {"owner/name": CI report page}; the CI member shows <page>?PR=<N>&sha=latest&name_0=PR
  default_dir      where new sessions start; memory_dir: the folder of the cards' memory notes
  extension_ids    Chrome extensions that may send actions to the board (default: the board's own, see extension/)
"""
import json
import os
import re
from dataclasses import dataclass, field
from typing import Optional

from kanban.paths import Paths

_PR_OR_ISSUE = re.compile(r"^https://github\.com/([^/\s]+)/([^/\s]+)/(?:pull|issues)/(\d+)/?$")
BACKPORT_HEAD = r"^(backport|cherrypick)/(?:.+/)?(\d+(?:\.\d+)*)/(\d+)$"
# The ID of the board's Chrome extension (extension/): Chrome derives it from the public key in its manifest.
EXTENSION_ID = "ggilibfbmmeflceofiiigkigknbigggh"


@dataclass(frozen=True)
class RepoRule:
    prefix: str = ""         # card id prefix ("": the repository name as a slug)
    label: str = ""          # short reference, with {n} ("": "<name>#{n}", or "#{n}" for the default repository)
    kind: str = ""           # kind of cards from its issues ("": fix)
    security: bool = False   # its issues can be security issues


@dataclass(frozen=True)
class Config:
    owner: str = ""
    default_repo: str = ""
    repos: dict = field(default_factory=dict)
    security_title: str = ""
    security_labels: frozenset = frozenset({"security"})
    not_security_label: str = ""
    crash_labels: frozenset = frozenset({"crash"})
    sync_head: str = ""
    sync_repo: str = ""
    backport_head: str = BACKPORT_HEAD
    bots: frozenset = frozenset()
    ci_reports: dict = field(default_factory=dict)
    default_dir: str = os.path.expanduser("~")
    memory_dir: str = ""
    extension_ids: frozenset = frozenset({EXTENSION_ID})

    @classmethod
    def load(cls, paths: Paths) -> "Config":
        path = paths.board_home / "config.json"
        if not path.exists():
            return cls()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("expected a JSON object")
            unknown = set(data) - set(cls.__dataclass_fields__)
            if unknown:
                raise ValueError(f"unknown keys: {', '.join(sorted(unknown))}")
            fields = dict(data)
            fields["repos"] = {name: RepoRule(**rule) for name, rule in (data.get("repos") or {}).items()}
            for key in ("security_labels", "crash_labels", "bots", "extension_ids"):
                if key in data:
                    fields[key] = frozenset(str(x).lower() for x in data[key])
            for key in ("default_dir", "memory_dir"):
                if data.get(key):
                    fields[key] = os.path.expanduser(data[key])
            for key in ("security_title", "sync_head", "backport_head"):
                re.compile(fields.get(key) or "")
            return cls(**fields)
        except (ValueError, TypeError, re.error) as e:
            raise ValueError(f"{path.name}: {e}") from None

    # ---- repositories ----

    def rule(self, repo: str) -> RepoRule:
        return self.repos.get(repo) or RepoRule()

    def id_prefix(self, repo: str) -> str:
        """The card id prefix of an "owner/name" repository."""
        return self.rule(repo).prefix or re.sub(r"[^a-z0-9]+", "-", repo.split("/")[-1].lower()).strip("-") or "repo"

    def kind_of(self, repo: str) -> str:
        return self.rule(repo).kind or "fix"

    def label_format(self, repo: str) -> str:
        return self.rule(repo).label or ("#{n}" if repo == self.default_repo else repo.split("/")[-1] + "#{n}")

    def sync_branch(self, number: str) -> Optional[str]:
        """The head branch of the sync PR that carries PR `number` of default_repo, from sync_head; None
        when the pattern does not give one branch name (then the board cannot look a sync PR up)."""
        pattern = self.sync_head.removeprefix("^").removesuffix("$")
        if pattern.count(r"(\d+)") != 1:
            return None
        branch = re.sub(r"\\([./\-_])", r"\1", pattern.replace(r"(\d+)", str(number)))
        return branch if re.fullmatch(r"[\w./-]+", branch) and re.match(self.sync_head, branch) else None

    def ref(self, url: str) -> str:
        """The short reference of a GitHub PR or issue URL, for example "#7" or "private#7"."""
        m = _PR_OR_ISSUE.match(url)
        if not m:
            return url
        owner, name, number = m.groups()
        return self.label_format(f"{owner}/{name}").replace("{n}", number)

    def public(self) -> dict:
        """What the web page needs to shorten references."""
        return {"default_repo": self.default_repo, "repos": {name: self.label_format(name) for name in self.repos}}


_current: Optional[Config] = None


def get() -> Config:
    """The configuration of this process (loaded once from the default board home)."""
    global _current
    if _current is None:
        _current = Config.load(Paths.default())
    return _current


def use(cfg: Optional[Config]) -> None:
    """Set the configuration of this process (tests; None: load it again at the next get)."""
    global _current
    _current = cfg
