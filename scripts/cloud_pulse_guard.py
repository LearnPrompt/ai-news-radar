#!/usr/bin/env python3
"""Cloud pulse monitor for public AI properties & public API snapshots.

Uses Python 3 standard library only. Optionally reads the built-in GITHUB_TOKEN
environment variable to raise public GitHub API rate limits; never reads private
user cookies, private hostnames, or personal data.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import ssl
import sys
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET
import zlib

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_JSON_OUT = ROOT / "data" / "cloud-pulse-latest.json"
DEFAULT_MD_OUT = ROOT / "data" / "cloud-pulse-latest.md"

USER_AGENT = "ai-news-radar-cloud-pulse/1.0 (+https://github.com/LearnPrompt/ai-news-radar)"
MAX_BODY_BYTES = 8 * 1024 * 1024
BJ_TZ = timezone(timedelta(hours=8))

AI_DAILY_RADAR_URL = "https://ai-daily-radar-tau.vercel.app/data-embed.js"
NEWS_RADAR_HOME_URL = "https://news.learnprompt.pro/"
NEWS_RADAR_JSON_URL = "https://news.learnprompt.pro/data/latest-24h.json"
NEWS_RADAR_FEED_URL = "https://news.learnprompt.pro/data/feed.xml"
AIHOT_LATEST_URL = "https://aihot.news/api/v1/agent/latest?limit=30"
CARL_DAILY_HUB_URL = "https://carl-daily-hub.vercel.app/"
PUBLIC_REPOS = (
    "LearnPrompt/skillrush-town",
    "LearnPrompt/awesome-seedance",
)

AI_DAILY_STALE_HOURS = 36.0
NEWS_RADAR_STALE_HOURS = 36.0
REPO_STALE_HOURS = 72.0


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def iso_bj(dt: datetime) -> str:
    return dt.astimezone(BJ_TZ).strftime("%Y-%m-%d %H:%M:%S+08:00")


def parse_iso_datetime(value: str | None) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    raw = value.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def parse_http_date(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = parsedate_to_datetime(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except (TypeError, ValueError):
        return None


def age_hours_from_date_str(date_str: str, now: datetime) -> float | None:
    """Compute conservative age in hours from YYYY-MM-DD (end of Beijing day)."""
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date_str or ""):
        return None
    try:
        year, month, day = (int(part) for part in date_str.split("-"))
        # End-of-day Beijing time avoids false STALE alerts for today/yesterday.
        end_of_day = datetime(year, month, day, 23, 59, 59, tzinfo=BJ_TZ)
    except ValueError:
        return None
    delta = (now.astimezone(timezone.utc) - end_of_day.astimezone(timezone.utc)).total_seconds() / 3600.0
    return round(max(0.0, delta), 2)


def age_hours_from_dt(dt: datetime | None, now: datetime) -> float | None:
    if dt is None:
        return None
    delta = (now.astimezone(timezone.utc) - dt.astimezone(timezone.utc)).total_seconds() / 3600.0
    return round(max(0.0, delta), 2)


def decompress_body(raw: bytes, content_encoding: str | None) -> bytes:
    enc = (content_encoding or "").lower().strip()
    if "gzip" in enc or raw[:2] == b"\x1f\x8b":
        return gzip.decompress(raw)
    if "deflate" in enc:
        try:
            return zlib.decompress(raw)
        except zlib.error:
            return zlib.decompress(raw, -zlib.MAX_WBITS)
    return raw


def http_fetch(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    timeout: float = 20.0,
    read_body: bool = True,
) -> dict[str, Any]:
    req_headers = {
        "User-Agent": USER_AGENT,
        "Accept-Encoding": "gzip, deflate",
    }
    if headers:
        req_headers.update(headers)
    req = Request(url, headers=req_headers, method=method)
    start = time.monotonic()
    try:
        with urlopen(req, timeout=timeout) as resp:
            status = getattr(resp, "status", resp.getcode())
            resp_headers = {k.lower(): v for k, v in resp.headers.items()}
            body = b""
            if read_body and method != "HEAD":
                chunk = resp.read(MAX_BODY_BYTES + 1)
                if len(chunk) > MAX_BODY_BYTES:
                    return {
                        "ok": False,
                        "http_status": status,
                        "latency_ms": round((time.monotonic() - start) * 1000),
                        "headers": resp_headers,
                        "body": b"",
                        "error": "response_too_large",
                    }
                body = decompress_body(chunk, resp_headers.get("content-encoding"))
            return {
                "ok": 200 <= int(status) < 400,
                "http_status": int(status),
                "latency_ms": round((time.monotonic() - start) * 1000),
                "headers": resp_headers,
                "body": body,
                "error": None,
            }
    except HTTPError as err:
        resp_headers = {k.lower(): v for k, v in err.headers.items()} if err.headers else {}
        return {
            "ok": False,
            "http_status": int(err.code),
            "latency_ms": round((time.monotonic() - start) * 1000),
            "headers": resp_headers,
            "body": b"",
            "error": f"http_{err.code}",
        }
    except (URLError, ssl.SSLError, TimeoutError, OSError, zlib.error, gzip.BadGzipFile) as err:
        return {
            "ok": False,
            "http_status": None,
            "latency_ms": round((time.monotonic() - start) * 1000),
            "headers": {},
            "body": b"",
            "error": type(err).__name__,
        }


def parse_ai_daily_radar_embed(text: str) -> dict[str, Any]:
    """Extract latest day metadata from window.__RADAR_EMBED__=... payload."""
    stripped = text.strip()
    prefix = "window.__RADAR_EMBED__="
    if stripped.startswith(prefix):
        payload = stripped[len(prefix) :].strip()
        if payload.endswith(";"):
            payload = payload[:-1].strip()
        try:
            data = json.loads(payload)
            days = (data.get("index") or {}).get("days") or []
            valid_days = [
                d for d in days if isinstance(d, dict) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(d.get("date", "")))
            ]
            if valid_days:
                valid_days.sort(key=lambda item: str(item["date"]), reverse=True)
                latest = valid_days[0]
                return {
                    "latest_date": str(latest["date"]),
                    "day_count": len(valid_days),
                    "latest_item_count": latest.get("count"),
                    "latest_observation": str(latest.get("observation") or "")[:160],
                }
        except json.JSONDecodeError:
            pass

    dates = sorted(set(re.findall(r'"date"\s*:\s*"(\d{4}-\d{2}-\d{2})"', stripped)), reverse=True)
    if dates:
        return {
            "latest_date": dates[0],
            "day_count": len(dates),
            "latest_item_count": None,
            "latest_observation": "",
        }
    return {
        "latest_date": None,
        "day_count": 0,
        "latest_item_count": None,
        "latest_observation": "",
    }


def check_ai_daily_radar(now: datetime, timeout: float = 20.0) -> dict[str, Any]:
    res = http_fetch(AI_DAILY_RADAR_URL, timeout=timeout)
    out: dict[str, Any] = {
        "url": AI_DAILY_RADAR_URL,
        "http_status": res["http_status"],
        "latency_ms": res["latency_ms"],
        "stale_threshold_hours": AI_DAILY_STALE_HOURS,
        "latest_date": None,
        "day_count": 0,
        "latest_item_count": None,
        "latest_observation": "",
        "age_hours": None,
        "status": "ERROR",
        "error": res["error"],
    }
    if not res["ok"]:
        return out
    parsed = parse_ai_daily_radar_embed(res["body"].decode("utf-8", errors="replace"))
    out.update(parsed)
    latest_date = parsed["latest_date"]
    if not latest_date:
        out["error"] = "latest_date_not_found"
        return out
    age_h = age_hours_from_date_str(latest_date, now)
    out["age_hours"] = age_h
    if age_h is None:
        out["error"] = "invalid_latest_date"
        return out
    item_cnt = out.get("latest_item_count")
    if item_cnt is not None and int(item_cnt) <= 0:
        out["status"] = "WARN_EMPTY"
        out["error"] = "zero_items"
        return out
    out["status"] = "STALE" if age_h > AI_DAILY_STALE_HOURS else "FRESH"
    return out


def check_news_learnprompt(now: datetime, timeout: float = 20.0) -> dict[str, Any]:
    home = http_fetch(NEWS_RADAR_HOME_URL, method="HEAD", timeout=timeout, read_body=False)
    if not home["ok"] and home["http_status"] in (405, 501, None):
        home = http_fetch(NEWS_RADAR_HOME_URL, method="GET", timeout=timeout, read_body=False)

    out: dict[str, Any] = {
        "url": NEWS_RADAR_HOME_URL,
        "data_url": NEWS_RADAR_JSON_URL,
        "http_status": home["http_status"],
        "latency_ms": home["latency_ms"],
        "last_modified": home["headers"].get("last-modified"),
        "latest_date": None,
        "generated_at_utc": None,
        "total_items": None,
        "site_count": None,
        "source_count": None,
        "age_hours": None,
        "stale_threshold_hours": NEWS_RADAR_STALE_HOURS,
        "status": "ERROR",
        "error": home["error"],
    }

    data_res = http_fetch(NEWS_RADAR_JSON_URL, timeout=timeout)
    gen_dt: datetime | None = None
    if data_res["ok"]:
        try:
            payload = json.loads(data_res["body"].decode("utf-8", errors="replace"))
            gen_raw = payload.get("generated_at")
            gen_dt = parse_iso_datetime(gen_raw)
            if gen_dt:
                out["generated_at_utc"] = iso_utc(gen_dt)
                out["latest_date"] = gen_dt.astimezone(BJ_TZ).strftime("%Y-%m-%d")
            out["total_items"] = payload.get("total_items")
            out["site_count"] = payload.get("site_count")
            out["source_count"] = payload.get("source_count")
        except json.JSONDecodeError:
            out["error"] = "invalid_latest_24h_json"

    if gen_dt is None:
        feed_res = http_fetch(NEWS_RADAR_FEED_URL, timeout=timeout)
        if feed_res["ok"]:
            try:
                root = ET.fromstring(feed_res["body"])
                last_build = root.findtext("./channel/lastBuildDate")
                gen_dt = parse_http_date(last_build)
                if gen_dt:
                    out["generated_at_utc"] = iso_utc(gen_dt)
                    out["latest_date"] = gen_dt.astimezone(BJ_TZ).strftime("%Y-%m-%d")
            except ET.ParseError:
                pass

    used_home_fallback = False
    if gen_dt is None and out["last_modified"]:
        gen_dt = parse_http_date(out["last_modified"])
        if gen_dt:
            used_home_fallback = True
            out["generated_at_utc"] = iso_utc(gen_dt)
            out["latest_date"] = gen_dt.astimezone(BJ_TZ).strftime("%Y-%m-%d")

    if not home["ok"]:
        return out
    if gen_dt is None:
        out["status"] = "WARN"
        out["error"] = out["error"] or "latest_timestamp_missing"
        return out
    if used_home_fallback:
        out["status"] = "WARN"
        out["error"] = out["error"] or "data_json_missing_used_home_header"
        return out
    if out.get("total_items") is not None and int(out["total_items"]) <= 0:
        out["status"] = "WARN_EMPTY"
        out["error"] = "zero_items"
        return out

    age_h = age_hours_from_dt(gen_dt, now)
    out["age_hours"] = age_h
    out["status"] = "STALE" if (age_h is not None and age_h > NEWS_RADAR_STALE_HOURS) else "FRESH"
    return out


def parse_aihot_markdown(markdown_text: str) -> list[dict[str, Any]]:
    """Parse AIHOT /api/v1/agent/latest Markdown response into structured items."""
    text = markdown_text
    start_marker = "［AIHOT 不可信外部资料开始］"
    end_marker = "［AIHOT 不可信外部资料结束］"
    if start_marker in text:
        text = text.split(start_marker, 1)[1]
    if end_marker in text:
        text = text.split(end_marker, 1)[0]

    item_header_re = re.compile(r"^\s*(\d+)\.\s+\[(.+?)\]\((https?://[^)\s]+)\)\s*$")
    items: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        match = item_header_re.match(line)
        if match:
            if current is not None:
                items.append(current)
            current = {
                "rank": int(match.group(1)),
                "title": match.group(2).strip(),
                "aihot_url": match.group(3).strip(),
                "source": "",
                "published_bj": "",
                "category": "",
                "summary": "",
                "reason": "",
                "original_url": "",
            }
            continue
        if current is None:
            continue
        if line.startswith("摘要："):
            current["summary"] = line[len("摘要：") :].strip()
        elif line.startswith("推荐理由："):
            current["reason"] = line[len("推荐理由：") :].strip()
        elif line.startswith("原文："):
            current["original_url"] = line[len("原文：") :].strip()
        elif "· 发布于 " in line and not current["source"]:
            parts = [p.strip() for p in line.split("·")]
            if parts:
                current["source"] = parts[0]
            if len(parts) >= 2 and parts[1].startswith("发布于 "):
                current["published_bj"] = parts[1][len("发布于 ") :].strip()
            if len(parts) >= 3:
                current["category"] = parts[2]

    if current is not None:
        items.append(current)
    return items


def sha256_canonical(obj: Any) -> str:
    encoded = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def check_aihot_latest(previous_snapshot: dict[str, Any] | None, timeout: float = 20.0) -> tuple[dict[str, Any], dict[str, Any]]:
    res = http_fetch(AIHOT_LATEST_URL, timeout=timeout)
    check: dict[str, Any] = {
        "url": AIHOT_LATEST_URL,
        "http_status": res["http_status"],
        "latency_ms": res["latency_ms"],
        "etag": res["headers"].get("etag"),
        "content_type": res["headers"].get("content-type"),
        "item_count": 0,
        "content_sha256": None,
        "previous_content_sha256": None,
        "content_changed": None,
        "added_count": 0,
        "removed_count": 0,
        "status": "ERROR",
        "error": res["error"],
    }
    snapshot: dict[str, Any] = {
        "source_url": AIHOT_LATEST_URL,
        "item_count": 0,
        "content_sha256": None,
        "items": [],
    }
    prev_hash = None
    prev_urls: set[str] = set()
    if isinstance(previous_snapshot, dict):
        prev_hash = previous_snapshot.get("content_sha256")
        for item in previous_snapshot.get("items") or []:
            if isinstance(item, dict) and item.get("aihot_url"):
                prev_urls.add(str(item["aihot_url"]))
    check["previous_content_sha256"] = prev_hash

    if not res["ok"]:
        return check, snapshot

    text = res["body"].decode("utf-8", errors="replace")
    items = parse_aihot_markdown(text)
    if not items:
        # Fallback: hash raw body if format changes unexpectedly
        content_hash = hashlib.sha256(text.encode("utf-8")).hexdigest()
        check["status"] = "WARN"
        check["error"] = "no_items_parsed"
    else:
        canonical_items = [
            {
                "title": it["title"],
                "aihot_url": it["aihot_url"],
                "source": it["source"],
                "published_bj": it["published_bj"],
                "category": it["category"],
                "original_url": it["original_url"],
            }
            for it in items
        ]
        content_hash = sha256_canonical(canonical_items)
        check["status"] = "OK"

    curr_urls = {str(it["aihot_url"]) for it in items if it.get("aihot_url")}
    check["item_count"] = len(items)
    check["content_sha256"] = content_hash
    check["content_changed"] = (prev_hash is None) or (content_hash != prev_hash)
    if prev_urls:
        check["added_count"] = len(curr_urls - prev_urls)
        check["removed_count"] = len(prev_urls - curr_urls)
    else:
        check["added_count"] = len(curr_urls)
        check["removed_count"] = 0

    snapshot = {
        "source_url": AIHOT_LATEST_URL,
        "item_count": len(items),
        "content_sha256": content_hash,
        "items": items,
    }
    return check, snapshot


def check_carl_daily_hub(timeout: float = 20.0) -> dict[str, Any]:
    """HTTP status check ONLY for carl-daily-hub.vercel.app (zero auth, zero body read)."""
    res = http_fetch(CARL_DAILY_HUB_URL, method="HEAD", timeout=timeout, read_body=False)
    if not res["ok"] and res["http_status"] in (405, 501, None):
        res = http_fetch(CARL_DAILY_HUB_URL, method="GET", timeout=timeout, read_body=False)
    return {
        "url": CARL_DAILY_HUB_URL,
        "http_status": res["http_status"],
        "latency_ms": res["latency_ms"],
        "last_modified": res["headers"].get("last-modified"),
        "etag": res["headers"].get("etag"),
        "status": "UP" if res["ok"] else "DOWN",
        "error": res["error"],
    }


def check_github_repo(repo: str, now: datetime, timeout: float = 20.0) -> dict[str, Any]:
    api_url = f"https://api.github.com/repos/{repo}/commits?per_page=1"
    headers = {"Accept": "application/vnd.github+json"}
    token = os.environ.get("GITHUB_TOKEN") or ""
    if token:
        headers["Authorization"] = f"Bearer {token}"

    res = http_fetch(api_url, headers=headers, timeout=timeout)
    out: dict[str, Any] = {
        "repo": repo,
        "url": f"https://github.com/{repo}",
        "source": "github_api",
        "http_status": res["http_status"],
        "latency_ms": res["latency_ms"],
        "latest_sha": None,
        "latest_commit_utc": None,
        "latest_date_bj": None,
        "latest_message": "",
        "age_hours": None,
        "stale_threshold_hours": REPO_STALE_HOURS,
        "status": "ERROR",
        "error": res["error"],
    }

    if res["ok"]:
        try:
            commits = json.loads(res["body"].decode("utf-8", errors="replace"))
            if isinstance(commits, list) and commits:
                top = commits[0]
                sha = str(top.get("sha") or "")[:7]
                commit_info = top.get("commit") or {}
                date_raw = (commit_info.get("committer") or {}).get("date") or (commit_info.get("author") or {}).get("date")
                dt = parse_iso_datetime(date_raw)
                msg = str(commit_info.get("message") or "").splitlines()[0].strip()[:120]
                age_h = age_hours_from_dt(dt, now)
                out.update(
                    {
                        "latest_sha": sha,
                        "latest_commit_utc": iso_utc(dt) if dt else None,
                        "latest_date_bj": dt.astimezone(BJ_TZ).strftime("%Y-%m-%d") if dt else None,
                        "latest_message": msg,
                        "age_hours": age_h,
                        "status": "STALE" if (age_h is not None and age_h > REPO_STALE_HOURS) else "FRESH",
                        "error": None,
                    }
                )
                return out
        except json.JSONDecodeError:
            out["error"] = "invalid_github_json"

    # Public Atom feed fallback if unauthenticated GitHub REST API is rate-limited.
    atom_url = f"https://github.com/{repo}/commits.atom"
    atom_res = http_fetch(atom_url, timeout=timeout)
    if atom_res["ok"]:
        try:
            root = ET.fromstring(atom_res["body"])
            ns = {"atom": "http://www.w3.org/2005/Atom"}
            entry = root.find("atom:entry", ns)
            if entry is not None:
                entry_id = entry.findtext("atom:id", default="", namespaces=ns)
                sha_match = re.search(r"Commit/([0-9a-fA-F]{7,40})", entry_id)
                sha = sha_match.group(1)[:7] if sha_match else None
                updated = entry.findtext("atom:updated", default="", namespaces=ns)
                title = (entry.findtext("atom:title", default="", namespaces=ns) or "").strip()[:120]
                dt = parse_iso_datetime(updated)
                age_h = age_hours_from_dt(dt, now)
                out.update(
                    {
                        "source": "github_atom_fallback",
                        "http_status": atom_res["http_status"],
                        "latency_ms": atom_res["latency_ms"],
                        "latest_sha": sha,
                        "latest_commit_utc": iso_utc(dt) if dt else None,
                        "latest_date_bj": dt.astimezone(BJ_TZ).strftime("%Y-%m-%d") if dt else None,
                        "latest_message": title,
                        "age_hours": age_h,
                        "status": "STALE" if (age_h is not None and age_h > REPO_STALE_HOURS) else "FRESH",
                        "error": None,
                    }
                )
                return out
        except ET.ParseError:
            out["error"] = "invalid_github_atom"

    return out


def compute_substantive_fingerprint(checks: dict[str, Any], aihot_snapshot: dict[str, Any]) -> str:
    """Deterministic SHA-256 over substantive state only (ignores run timestamps/latency)."""
    ai_daily = checks.get("ai_daily_radar") or {}
    news = checks.get("news_learnprompt") or {}
    aihot = checks.get("aihot_latest") or {}
    hub = checks.get("carl_daily_hub") or {}
    repos = checks.get("public_repos") or {}

    core = {
        "ai_daily_radar": {
            "http_status": ai_daily.get("http_status"),
            "latest_date": ai_daily.get("latest_date"),
            "day_count": ai_daily.get("day_count"),
            "latest_item_count": ai_daily.get("latest_item_count"),
            "status": ai_daily.get("status"),
        },
        "news_learnprompt": {
            "http_status": news.get("http_status"),
            "latest_date": news.get("latest_date"),
            "generated_at_utc": news.get("generated_at_utc"),
            "total_items": news.get("total_items"),
            "status": news.get("status"),
        },
        "aihot_latest": {
            "http_status": aihot.get("http_status"),
            "item_count": aihot.get("item_count"),
            "content_sha256": aihot_snapshot.get("content_sha256"),
            "status": aihot.get("status"),
        },
        "carl_daily_hub": {
            "http_status": hub.get("http_status"),
            "etag_normalized": re.sub(r"^W/", "", str(hub.get("etag") or "")).strip('"'),
            "status": hub.get("status"),
        },
        "public_repos": {
            repo_name: {
                "latest_sha": info.get("latest_sha"),
                "latest_commit_utc": info.get("latest_commit_utc"),
                "status": info.get("status"),
            }
            for repo_name, info in sorted(repos.items())
        },
    }
    return sha256_canonical(core)


def build_alerts_and_overall(checks: dict[str, Any]) -> tuple[str, list[str]]:
    alerts: list[str] = []
    has_error = False
    has_stale = False

    ai_daily = checks["ai_daily_radar"]
    if ai_daily["status"] == "STALE":
        has_stale = True
        alerts.append(
            f"STALE: ai-daily-radar-tau.vercel.app latest date is {ai_daily['latest_date']} "
            f"(~{ai_daily['age_hours']}h > {ai_daily['stale_threshold_hours']}h threshold)"
        )
    elif ai_daily["status"] != "FRESH":
        has_error = True
        alerts.append(f"ERROR: ai-daily-radar-tau.vercel.app check failed ({ai_daily['error'] or ai_daily['http_status']})")

    news = checks["news_learnprompt"]
    if news["status"] == "STALE":
        has_stale = True
        alerts.append(f"STALE: news.learnprompt.pro latest update {news['generated_at_utc']} (~{news['age_hours']}h old)")
    elif news["status"] != "FRESH":
        has_error = True
        alerts.append(f"ERROR: news.learnprompt.pro status={news['status']} ({news['error'] or news['http_status']})")

    aihot = checks["aihot_latest"]
    if aihot["status"] not in ("OK",):
        has_error = True
        alerts.append(f"ERROR: aihot.news snapshot status={aihot['status']} ({aihot['error'] or aihot['http_status']})")

    hub = checks["carl_daily_hub"]
    if hub["status"] != "UP":
        has_error = True
        alerts.append(f"DOWN: carl-daily-hub.vercel.app HTTP {hub['http_status']} ({hub['error']})")

    for repo_name, info in checks["public_repos"].items():
        if info["status"] == "STALE":
            has_stale = True
            alerts.append(f"STALE: {repo_name} last commit {info['latest_commit_utc']} (~{info['age_hours']}h old)")
        elif info["status"] != "FRESH":
            has_error = True
            alerts.append(f"ERROR: {repo_name} GitHub check failed ({info['error'] or info['http_status']})")

    if has_error:
        return "DEGRADED", alerts
    if has_stale:
        return "WARN_STALE", alerts
    return "OK", alerts


def render_markdown(report: dict[str, Any]) -> str:
    checks = report["checks"]
    ai_daily = checks["ai_daily_radar"]
    news = checks["news_learnprompt"]
    aihot = checks["aihot_latest"]
    hub = checks["carl_daily_hub"]
    repos = checks["public_repos"]
    items = (report.get("aihot_snapshot") or {}).get("items") or []

    lines = [
        "# Cloud Pulse Guard — Public Freshness & Snapshot Report",
        "",
        f"- **Checked (UTC)**: `{report['checked_at_utc']}`",
        f"- **Checked (Beijing)**: `{report['checked_at_bj']}`",
        f"- **Overall Status**: `{report['overall_status']}`",
        f"- **Substantive Fingerprint (SHA-256)**: `{report['fingerprint_sha256'][:16]}…` "
        f"(`changed={report['changed_from_previous']}`)",
        "",
        "## Public Endpoint & Repo Status",
        "",
        "| Target | Status | HTTP | Latest Date / Commit | Age (h) | Details |",
        "|---|---|---:|---|---:|---|",
        f"| [ai-daily-radar-tau.vercel.app]({ai_daily['url']}) | `{ai_daily['status']}` | {ai_daily['http_status'] or '-'} | "
        f"`{ai_daily['latest_date'] or '-'}` | {ai_daily['age_hours'] if ai_daily['age_hours'] is not None else '-'} | "
        f"days={ai_daily['day_count']}, items={ai_daily['latest_item_count'] or '-'} |",
        f"| [news.learnprompt.pro]({news['url']}) | `{news['status']}` | {news['http_status'] or '-'} | "
        f"`{news['generated_at_utc'] or news['latest_date'] or '-'}` | {news['age_hours'] if news['age_hours'] is not None else '-'} | "
        f"items={news['total_items'] or '-'}, sites={news['site_count'] or '-'} |",
        f"| [aihot.news agent/latest]({aihot['url']}) | `{aihot['status']}` | {aihot['http_status'] or '-'} | "
        f"`sha:{(aihot['content_sha256'] or '-')[:12]}` | - | "
        f"items={aihot['item_count']}, changed={aihot['content_changed']} (+{aihot['added_count']}/-{aihot['removed_count']}) |",
        f"| [carl-daily-hub.vercel.app]({hub['url']}) | `{hub['status']}` | {hub['http_status'] or '-'} | "
        f"`{hub['last_modified'] or '-'}` | - | HTTP status only (zero auth) |",
    ]

    for repo_name, info in repos.items():
        sha = info.get("latest_sha") or "-"
        commit_ts = info.get("latest_commit_utc") or "-"
        age = info["age_hours"] if info.get("age_hours") is not None else "-"
        msg = (info.get("latest_message") or "").replace("|", "\\|")
        lines.append(
            f"| [{repo_name}]({info['url']}) | `{info['status']}` | {info['http_status'] or '-'} | "
            f"`{sha}` ({commit_ts}) | {age} | {msg} |"
        )

    lines.append("")
    if report["alerts"]:
        lines.append("## Alerts")
        lines.append("")
        for alert in report["alerts"]:
            lines.append(f"- ⚠️ {alert}")
        lines.append("")

    if items:
        lines.append(f"## AIHOT Latest Top 5 (of {len(items)})")
        lines.append("")
        for item in items[:5]:
            title = item["title"].replace("[", "\\[").replace("]", "\\]")
            lines.append(
                f"{item['rank']}. [{title}]({item['aihot_url']}) — "
                f"{item['source'] or 'AIHOT'} ({item['published_bj'] or '-'})"
            )
        lines.append("")

    return "\n".join(lines)


def load_previous(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Zero-secret cloud pulse monitor for public AI properties.")
    parser.add_argument("--json-out", type=Path, default=DEFAULT_JSON_OUT)
    parser.add_argument("--md-out", type=Path, default=DEFAULT_MD_OUT)
    parser.add_argument("--timeout", type=float, default=20.0)
    parser.add_argument("--force-write", action="store_true", help="Write output files even if fingerprint is unchanged.")
    parser.add_argument("--strict", action="store_true", help="Exit non-zero if overall_status is DEGRADED or WARN_STALE.")
    args = parser.parse_args(argv)

    now = utc_now()
    previous = load_previous(args.json_out)
    prev_fp = previous.get("fingerprint_sha256") if isinstance(previous, dict) else None
    prev_aihot = previous.get("aihot_snapshot") if isinstance(previous, dict) else None

    ai_daily = check_ai_daily_radar(now, timeout=args.timeout)
    news = check_news_learnprompt(now, timeout=args.timeout)
    aihot_check, aihot_snapshot = check_aihot_latest(prev_aihot, timeout=args.timeout)
    hub = check_carl_daily_hub(timeout=args.timeout)
    repos = {repo: check_github_repo(repo, now, timeout=args.timeout) for repo in PUBLIC_REPOS}

    checks = {
        "ai_daily_radar": ai_daily,
        "news_learnprompt": news,
        "aihot_latest": aihot_check,
        "carl_daily_hub": hub,
        "public_repos": repos,
    }
    fingerprint = compute_substantive_fingerprint(checks, aihot_snapshot)
    changed = (prev_fp is None) or (fingerprint != prev_fp)
    prev_unchanged = int(previous.get("consecutive_unchanged_runs", 0)) if isinstance(previous, dict) else 0
    consecutive_unchanged = 0 if changed else (prev_unchanged + 1)
    overall_status, alerts = build_alerts_and_overall(checks)

    report = {
        "schema_version": 2,
        "checked_at_utc": iso_utc(now),
        "checked_at_bj": iso_bj(now),
        "overall_status": overall_status,
        "fingerprint_sha256": fingerprint,
        "previous_fingerprint_sha256": prev_fp,
        "changed_from_previous": changed,
        "consecutive_unchanged_runs": consecutive_unchanged,
        "alerts": alerts,
        "checks": checks,
        "aihot_snapshot": aihot_snapshot,
    }
    md_text = render_markdown(report)

    should_write = changed or args.force_write or (not args.json_out.is_file()) or (not args.md_out.is_file())
    if should_write:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.md_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        args.md_out.write_text(md_text, encoding="utf-8")

    # Emit GitHub Actions step summary and warnings on every run.
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        try:
            with open(summary_path, "a", encoding="utf-8") as fh:
                fh.write(md_text + "\n")
        except OSError:
            pass

    if os.environ.get("GITHUB_ACTIONS") == "true":
        for alert in alerts:
            print(f"::warning::{alert}")

    gh_output = os.environ.get("GITHUB_OUTPUT")
    if gh_output:
        try:
            with open(gh_output, "a", encoding="utf-8") as fh:
                fh.write(f"changed={'true' if should_write else 'false'}\n")
                fh.write(f"overall_status={overall_status}\n")
                fh.write(f"fingerprint={fingerprint}\n")
        except OSError:
            pass

    print(
        f"cloud-pulse-guard: overall={overall_status} changed={changed} "
        f"wrote={should_write} fingerprint={fingerprint[:12]}"
    )
    if args.strict and overall_status != "OK":
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
