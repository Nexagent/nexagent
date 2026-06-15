"""Cross-repo notifications: GitHub issues in consumer repos + Slack summary.

Opt-in via the `notifications` config block; intended for post-merge workflows
on the default branch only. All tokens come from environment variables.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import typer

from impact_agent.config import LinkedRepo, ProjectConfig
from impact_agent.snapshot.reader import read_lock

_TOKEN_ENV = "IMPACT_AGENT_GIT_TOKEN"
_TIMEOUT_S = 15
_API_BASE = "https://api.github.com"


@dataclass
class BreakingSection:
    title: str  # e.g. "Invoice.BillTo renamed to Payee"
    body: str  # the full markdown section
    consumers: list[str]  # consumer repo names with HIGH risk


def parse_report_sections(report_text: str) -> list[BreakingSection]:
    """Extract breaking-change sections and their HIGH-risk consumers from a report."""
    sections: list[BreakingSection] = []
    parts = re.split(r"^## ", report_text, flags=re.MULTILINE)
    for part in parts:
        if not part.startswith("🔴 BREAKING"):
            continue
        lines = part.splitlines()
        title = lines[0].split("—", 1)[-1].strip() if "—" in lines[0] else lines[0].strip()
        consumers: list[str] = []
        for line in lines:
            match = re.match(r"^\|\s*([^|]+?)\s*\|[^|]*\|\s*HIGH\s*\|", line)
            if match and match.group(1) not in ("Consumer", "---"):
                consumers.append(match.group(1))
        sections.append(BreakingSection(title=title, body="## " + part, consumers=consumers))
    return sections


def marker_hash(provider_commit: str | None, title: str) -> str:
    raw = f"{provider_commit or 'unknown'}:{title}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _github_org_repo(remote: str) -> str | None:
    parts = urlsplit(remote if "://" in remote else f"https://{remote}")
    if parts.netloc != "github.com":
        return None
    path = parts.path.strip("/")
    if path.endswith(".git"):
        path = path[: -len(".git")]
    return path if path.count("/") == 1 else None


def _api_request(
    method: str, url: str, token: str, payload: dict[str, Any] | None = None
) -> Any:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = urllib.request.Request(url, data=data, method=method)
    request.add_header("Authorization", f"token {token}")
    request.add_header("Accept", "application/vnd.github+json")
    request.add_header("User-Agent", "impact-agent")
    if data is not None:
        request.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(request, timeout=_TIMEOUT_S) as resp:  # noqa: S310
        return json.loads(resp.read().decode("utf-8"))


def _find_existing_issue(org_repo: str, marker: str, token: str, labels: list[str]) -> int | None:
    label_param = f"&labels={','.join(labels)}" if labels else ""
    url = f"{_API_BASE}/repos/{org_repo}/issues?state=open&per_page=100{label_param}"
    try:
        issues = _api_request("GET", url, token)
    except (urllib.error.URLError, urllib.error.HTTPError, json.JSONDecodeError):
        return None
    for issue in issues:
        if marker in (issue.get("body") or ""):
            number: int = issue["number"]
            return number
    return None


def _notify_github_issue(
    consumer: LinkedRepo,
    section: BreakingSection,
    provider_name: str,
    marker: str,
    labels: list[str],
    token: str,
    *,
    dry_run: bool,
) -> None:
    if not consumer.remote:
        typer.echo(f"  skip {consumer.name}: no remote URL configured", err=True)
        return
    org_repo = _github_org_repo(consumer.remote)
    if org_repo is None:
        typer.echo(f"  skip {consumer.name}: remote is not a github.com repo", err=True)
        return

    title = f"[impact-agent] Breaking change in {provider_name}: {section.title}"
    body = f"<!-- impact-agent:{marker} -->\n{section.body}"
    payload = {"title": title, "body": body, "labels": labels}

    if dry_run:
        typer.echo(f"  [dry-run] would open/update issue in {org_repo}:")
        typer.echo(json.dumps(payload, indent=2))
        return

    existing = _find_existing_issue(org_repo, marker, token, labels)
    try:
        if existing is not None:
            _api_request(
                "PATCH", f"{_API_BASE}/repos/{org_repo}/issues/{existing}", token, payload
            )
            typer.echo(f"  updated issue #{existing} in {org_repo}")
        else:
            created = _api_request("POST", f"{_API_BASE}/repos/{org_repo}/issues", token, payload)
            typer.echo(f"  opened issue #{created.get('number')} in {org_repo}")
    except (urllib.error.URLError, urllib.error.HTTPError) as exc:
        typer.echo(f"  failed to notify {org_repo}: {exc}", err=True)


def _notify_slack(url: str, summary: str, *, dry_run: bool) -> None:
    payload = {"text": summary}
    if dry_run:
        typer.echo("  [dry-run] would post to Slack:")
        typer.echo(json.dumps(payload, indent=2))
        return
    data = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        url, data=data, headers={"Content-Type": "application/json"}, method="POST"
    )
    try:
        with urllib.request.urlopen(request, timeout=_TIMEOUT_S):  # noqa: S310
            pass
        typer.echo("  Slack summary sent")
    except (urllib.error.URLError, urllib.error.HTTPError) as exc:
        typer.echo(f"  Slack notification failed: {exc}", err=True)


def run_notify(repo_root: Path, config: ProjectConfig, report: Path, *, dry_run: bool) -> int:
    if config.notifications is None or not config.notifications.channels:
        typer.echo("No notification channels configured (notifications.channels).", err=True)
        return 4
    if not report.is_file():
        typer.echo(f"Report not found: {report}", err=True)
        return 4

    sections = parse_report_sections(report.read_text(encoding="utf-8"))
    breaking_with_consumers = [s for s in sections if s.consumers]
    if not breaking_with_consumers:
        typer.echo("No HIGH-risk breaking impacts in the report; nothing to notify.")
        return 0

    lock = read_lock(repo_root, config) or {}
    provider_commit = lock.get("commit")
    provider_name = config.project.name
    linked_by_name = {r.name: r for r in config.linked_repos}

    token = os.environ.get(_TOKEN_ENV, "")
    github_channels = [c for c in config.notifications.channels if c.type == "github_issue"]
    slack_channels = [c for c in config.notifications.channels if c.type == "slack_webhook"]

    if github_channels and not token and not dry_run:
        typer.echo(f"{_TOKEN_ENV} is required for github_issue notifications.", err=True)
        return 4

    for section in breaking_with_consumers:
        marker = marker_hash(str(provider_commit) if provider_commit else None, section.title)
        typer.echo(f"Breaking change: {section.title}")
        for channel in github_channels:
            for consumer_name in section.consumers:
                consumer = linked_by_name.get(consumer_name)
                if consumer is None:
                    typer.echo(f"  skip {consumer_name}: not in linked_repos", err=True)
                    continue
                _notify_github_issue(
                    consumer,
                    section,
                    provider_name,
                    marker,
                    channel.labels,
                    token,
                    dry_run=dry_run,
                )

    # One Slack summary per merge, not per impact
    for channel in slack_channels:
        url = os.environ.get(channel.url_env or "", "")
        if not url:
            typer.echo(
                f"  skip slack: env var '{channel.url_env}' not set", err=True
            )
            continue
        lines = [f"impact-agent: breaking contract changes merged in {provider_name}:"]
        for section in breaking_with_consumers:
            lines.append(f"• {section.title} → {', '.join(section.consumers)}")
        _notify_slack(url, "\n".join(lines), dry_run=dry_run)

    return 0
