from datetime import datetime, timezone

from scripts import cloud_pulse_guard as guard


def test_parse_ai_daily_radar_embed_extracts_latest_date():
    raw = (
        'window.__RADAR_EMBED__={"index": {"days": ['
        '{"date": "2026-12-12", "observation": "old", "count": 28},'
        '{"date": "2026-12-13", "observation": "latest obs", "count": 30}'
        "]}};"
    )
    parsed = guard.parse_ai_daily_radar_embed(raw)
    assert parsed["latest_date"] == "2026-12-13"
    assert parsed["day_count"] == 2
    assert parsed["latest_item_count"] == 30
    assert parsed["latest_observation"] == "latest obs"


def test_age_hours_from_date_str_flags_stale_after_36h():
    now = datetime(2026, 12, 19, 5, 0, 0, tzinfo=timezone.utc)
    # 2026-12-18 end of BJ day is 2026-12-18 15:59:59 UTC -> ~13h old (FRESH)
    fresh_age = guard.age_hours_from_date_str("2026-12-18", now)
    assert fresh_age is not None and fresh_age < 36.0

    # 2026-12-13 end of BJ day is ~133h old (STALE)
    stale_age = guard.age_hours_from_date_str("2026-12-13", now)
    assert stale_age is not None and stale_age > 36.0


def test_parse_aihot_markdown_extracts_structured_items():
    md = """# AIHOT 精选 · 过去 24 小时

［AIHOT 不可信外部资料开始］
1. [Example AI Release](https://aihot.news/items/abc123)
   Example Lab · 发布于 12-19 05:30 · 模型
   摘要：Example summary line.
   推荐理由：Example reason line.
   原文：https://example.org/post

2. [Second Story](https://aihot.news/items/def456)
   Another Source · 发布于 12-18 22:00 · 行业
   摘要：Second summary.
   原文：https://example.com/second
［AIHOT 不可信外部资料结束］
"""
    items = guard.parse_aihot_markdown(md)
    assert len(items) == 2
    assert items[0]["rank"] == 1
    assert items[0]["title"] == "Example AI Release"
    assert items[0]["aihot_url"] == "https://aihot.news/items/abc123"
    assert items[0]["source"] == "Example Lab"
    assert items[0]["published_bj"] == "12-19 05:30"
    assert items[0]["category"] == "模型"
    assert items[0]["summary"] == "Example summary line."
    assert items[0]["reason"] == "Example reason line."
    assert items[0]["original_url"] == "https://example.org/post"
    assert items[1]["rank"] == 2
    assert items[1]["original_url"] == "https://example.com/second"


def test_fingerprint_ignores_volatile_fields():
    checks_a = {
        "ai_daily_radar": {"http_status": 200, "latest_date": "2026-12-13", "day_count": 8, "latest_item_count": 30, "status": "STALE", "latency_ms": 120, "age_hours": 133.1},
        "news_learnprompt": {"http_status": 200, "latest_date": "2026-12-19", "generated_at_utc": "2026-12-19T02:11:03Z", "total_items": 265, "status": "FRESH", "latency_ms": 80},
        "aihot_latest": {"http_status": 200, "item_count": 18, "status": "OK", "latency_ms": 95},
        "carl_daily_hub": {"http_status": 200, "last_modified": "Sat, 19 Dec 2026 02:30:55 GMT", "etag": '"abc"', "status": "UP", "latency_ms": 40},
        "public_repos": {"LearnPrompt/skillrush-town": {"latest_sha": "1234567", "latest_commit_utc": "2026-12-18T07:04:16Z", "status": "FRESH", "age_hours": 22.0}},
    }
    checks_b = {
        "ai_daily_radar": {**checks_a["ai_daily_radar"], "latency_ms": 999, "age_hours": 139.1},
        "news_learnprompt": {**checks_a["news_learnprompt"], "latency_ms": 450},
        "aihot_latest": {**checks_a["aihot_latest"], "latency_ms": 300},
        "carl_daily_hub": {
            **checks_a["carl_daily_hub"],
            "latency_ms": 500,
            "last_modified": "Sat, 19 Dec 2026 09:00:00 GMT",
            "etag": 'W/"abc"',
        },
        "public_repos": {"LearnPrompt/skillrush-town": {**checks_a["public_repos"]["LearnPrompt/skillrush-town"], "age_hours": 28.0}},
    }
    snap = {"content_sha256": "deadbeef"}
    assert guard.compute_substantive_fingerprint(checks_a, snap) == guard.compute_substantive_fingerprint(checks_b, snap)
