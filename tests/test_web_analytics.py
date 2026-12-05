from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# Cloudflare Web Analytics（站点 news.learnprompt.pro）：Pages 上线的四个页面都要挂，
# 用来统计 Radar 自己的访客和 goodcase 等来源带来的访客。
BEACON = 'data-cf-beacon=\'{"token": "1ba6fadd5c104be181ade7ed10581610"}\''


def test_every_published_page_loads_cloudflare_web_analytics():
    for page in ["index.html", "en/index.html", "classic/index.html", "legacy/index.html"]:
        html = (ROOT / page).read_text(encoding="utf-8")
        head = html.split("</head>", 1)[0]
        # 必须 async：defer 脚本按顺序执行，统计请求一挂起，后面的 app.js 就初始化不了。
        assert '<script async src="https://static.cloudflareinsights.com/beacon.min.js"' in head, page
        assert BEACON in head, page
