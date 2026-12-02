"""Offline check of tools/aidetect/build_dataset.py: bio rules, per-source labels, the mixed-account rule,
splits and caps, on fixtures in a temp dir (no network, no Pillow).
Run with: python3 tools/aidetect/test_build_dataset.py
"""
import json
import pathlib
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import build_dataset as bd  # noqa: E402
import collect_pixiv  # noqa: E402

BIOS = {
    "AI学習禁止 / No AI training": "no_ai",
    "無断転載・AI学習禁止": "no_ai",
    "原神AIイラスト投稿してます": "ai",
    "#AIart NovelAI": "ai",
    "Not an AI artist, everything hand drawn": "no_ai",
    "Paint Tool SAI art, commissions open": None,
    "PixivID:5042278": None,
    "機械学習・データセットへの利用禁止": "no_ml",
    "Do not use my art for machine learning": "no_ml",
    "AI生成作品はNG": "no_ai",
    "AI绘画 | Stable Diffusion": "ai",
}
for text, want in BIOS.items():
    assert bd.bio_class(text) == want, (text, bd.bio_class(text), want)
assert bd.PIXIV_LINK.search("PixivID:5042278").group(1) == "5042278"
assert bd.PIXIV_LINK.search("https://www.pixiv.net/users/123456").group(1) == "123456"
assert bd.game_of(["フリーナ", "原神"]) == "原神" and bd.game_of(["崩壊スターレイル"]) == "星铁" and bd.game_of(["x"]) == "其他"


def jsonl(path, rows):
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")


with tempfile.TemporaryDirectory() as tmp:
    tmp = pathlib.Path(tmp)
    px = tmp / "pixiv"
    (px / "raw").mkdir(parents=True)
    jsonl(px / "users.jsonl", [
        {"user_id": "1", "name": "human", "comment": ""},
        {"user_id": "2", "name": "ai", "comment": "AIイラスト"},
        {"user_id": "3", "name": "noml", "comment": "機械学習への利用禁止 連絡先\u0085はこちら"},
    ])
    works = [
        {"id": "10", "user_id": "1", "ai_type": 1, "date": "2026-01-01T00:00:00+00:00", "tags": ["原神"]},
        {"id": "11", "user_id": "1", "ai_type": 0, "date": "2021-05-01T00:00:00+00:00", "tags": []},
        {"id": "12", "user_id": "1", "ai_type": 0, "date": "2022-09-01T00:00:00+00:00", "tags": []},
        {"id": "13", "user_id": "1", "ai_type": 0, "date": "2024-01-01T00:00:00+00:00", "tags": []},
        {"id": "14", "user_id": "1", "ai_type": 1, "date": "2025-01-01T00:00:00+00:00", "tags": []},
        {"id": "15", "user_id": "1", "ai_type": 1, "date": "2025-02-01T00:00:00+00:00", "tags": []},
        {"id": "20", "user_id": "2", "ai_type": 2, "date": "2026-01-01T00:00:00+00:00", "tags": ["鳴潮"]},
        {"id": "21", "user_id": "2", "ai_type": 0, "date": "2022-09-01T00:00:00+00:00", "tags": []},
        {"id": "30", "user_id": "3", "ai_type": 1, "date": "2026-01-01T00:00:00+00:00", "tags": []},
        {"id": "40", "user_id": "1", "ai_type": 1, "date": "2026-01-01T00:00:00+00:00", "tags": ["NovelAI"]},
        {"id": "41", "user_id": "1", "ai_type": 0, "date": "2022-10-01T00:00:00+00:00", "tags": ["AIイラスト"]},
        {"id": "42", "user_id": "1", "ai_type": 1, "date": "2026-01-01T00:00:00+00:00", "tags": [],
         "description": "<strong>AI生成</strong>した画像に加筆"},
        {"id": "43", "user_id": "1", "ai_type": 1, "date": "2026-01-01T00:00:00+00:00", "tags": ["AI学習禁止"]},
        {"id": "44", "user_id": "1", "ai_type": 1, "date": "2026-01-01T00:00:00+00:00", "tags": []},
    ]
    jsonl(px / "works.jsonl", [{**w, "pages": 1, "file": f"raw/{w['id']}_p0.png"} for w in works])
    jsonl(px / "descriptions.jsonl", [{"id": "44", "description": "Stable Diffusion で生成"}])  # backfilled caption
    # a bio with U+2028 / U+0085 must not split its jsonl line (it stopped every later collect run once)
    assert collect_pixiv.Collector(px, 0).users == {"1", "2", "3"}
    rows = {r["work"]: r for r in bd.pixiv_rows(px, core={"1"})}
    assert rows["pixiv:10"]["label"] == "0" and rows["pixiv:10"]["game"] == "原神" and rows["pixiv:10"]["core"]
    assert rows["pixiv:11"]["label"] == "0" and rows["pixiv:11"]["evidence"] == "date"
    assert rows["pixiv:12"]["label"] == "pending_human"
    assert "pixiv:13" not in rows  # undeclared and after 2022: no evidence either way
    assert rows["pixiv:20"]["label"] == "1" and rows["pixiv:20"]["game"] == "鸣潮"
    assert "pixiv:21" not in rows  # AI author's undeclared 2022H2 work is not trusted as human
    assert rows["pixiv:30"]["bio"] == "no_ml"
    assert "pixiv:40" not in rows and "pixiv:42" not in rows and "pixiv:44" not in rows  # declared human, says AI
    assert rows["pixiv:41"]["label"] == "1" and rows["pixiv:41"]["evidence"] == "pixiv_text_ai"
    assert rows["pixiv:43"]["label"] == "0"  # "AI学習禁止" tag is a refusal, not an AI marker
    assert bd.pixiv_human_authors(px) == {"1"}  # 3 declared works, all non-AI (user 3 has only one)

    xd = tmp / "x" / "twitter"
    xd.mkdir(parents=True)

    def tweet(tid, uid, date, content="", desc="", hashtags=None, num=1, ext="jpg"):
        image = xd / f"{tid}_{num}.{ext}"
        image.write_bytes(b"x")
        meta = {"category": "twitter", "tweet_id": tid, "num": num, "date": date, "content": content,
                "hashtags": hashtags, "author": {"id": uid, "description": desc}}
        (xd / f"{tid}_{num}.{ext}.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")

    tweet(100, 7, "2026-03-01 00:00:00", hashtags=["AIart"])              # tagged AI
    tweet(101, 7, "2026-03-02 00:00:00")                                  # same account, untagged: dropped
    tweet(102, 7, "2021-03-02 00:00:00")                                  # same account before AI: human
    tweet(103, 8, "2026-03-01 00:00:00", desc="AI学習禁止")                # refuses AI: human
    tweet(104, 9, "2026-03-01 00:00:00", desc="pixiv: 555")               # linked to an all-human pixiv user
    tweet(105, 9, "2026-03-01 00:00:00", desc="pixiv: 555", num=2)        # second image of a tweet: skipped
    tweet(106, 6, "2026-03-01 00:00:00")                                  # no evidence: dropped
    tweet(107, 6, "2022-10-01 00:00:00")                                  # 2022H2: pending
    tweet(108, 7, "2026-03-01 00:00:00", hashtags=["AIart"], ext="mp4")  # video: never a row
    xrows = {r["work"]: r for r in bd.x_rows(tmp / "x", {"555"})}
    assert xrows["x:100"]["label"] == "1" and xrows["x:100"]["evidence"] == "x_tag"
    assert "x:101" not in xrows and xrows["x:102"]["label"] == "0"
    assert xrows["x:103"]["label"] == "0" and xrows["x:103"]["evidence"] == "x_refuses_ai"
    assert xrows["x:104"]["evidence"] == "x_pixiv_human" and "x:105" not in xrows
    assert "x:108" not in xrows
    assert "x:106" not in xrows and xrows["x:107"]["label"] == "pending_human"

    def gw(work, author, title="", tags=(), key="k.jpg"):
        source, sid = work.split(":")
        url = f"https://x.com/{author}" if source == "x" else f"https://example.com/{author}"
        return {"work_id": work, "source": source, "source_id": sid, "author": author, "author_url": url,
                "title": title, "tags": list(tags), "key": key}
    gallery = tmp / "gallery_works.json"
    gallery.write_text(json.dumps([
        gw("x:100", "a", tags=["AI生成"]),                          # already scraped: skipped
        gw("x:200", "b", tags=["原神", "AI生成"]),
        gw("x:201", "b", "今日の落書き"),                            # other work of an AI author: dropped
        gw("x:300", "Refuser", "新作"),                             # bio refuses AI
        gw("douyin:1", "c", "芙宁娜 #板绘 #procreate"),
        gw("douyin:2", "c", "芙宁娜", key=None),                    # no page-0 image
        gw("douyin:3", "e", "AI绘画 芙宁娜"),
        gw("douyin:4", "f", "芙宁娜"),
        gw("pixiv:5", "d"), gw("pixiv:6", "d"), gw("pixiv:7", "g"),
    ]))
    text = tmp / "gallery_text"
    text.mkdir()
    (text / "pixiv_works.jsonl").write_text("\n".join(json.dumps(w) for w in [
        {"id": "5", "user_id": "55", "ai_type": 1, "tags": [], "description": "", "date": "2026-05-01T00:00:00"},
        {"id": "6", "user_id": "55", "ai_type": 0, "tags": [], "description": "Made with <b>NovelAI</b>", "date": ""},
        {"id": "7", "user_id": "77", "ai_type": 0, "tags": [], "description": "", "date": "2021-01-01T00:00:00"}]))
    (text / "users.jsonl").write_text(json.dumps({"user_id": "55", "name": "d", "comment": ""}))
    (text / "x_users.jsonl").write_text(json.dumps({"handle": "Refuser", "id": "9", "description": "No AI art please"}))
    grows = {r["work"]: r for r in bd.gallery_rows(gallery, seen={"x:100"}, text_root=text)}
    assert set(grows) == {"x:200", "x:300", "douyin:1", "douyin:3", "douyin:4", "pixiv:6", "pixiv:7"}
    assert grows["pixiv:7"]["label"] == "0" and grows["pixiv:7"]["evidence"] == "date"  # posted before anime AI
    assert grows["x:200"]["evidence"] == "gallery_tag" and grows["x:200"]["file"] == "gallery:k.jpg"
    assert grows["x:300"]["label"] == "0" and grows["x:300"]["author"] == "x:9"
    assert grows["douyin:1"]["label"] == "text_human" and grows["douyin:3"]["evidence"] == "gallery_text_ai"
    assert grows["douyin:4"]["label"] == "pending_human"
    assert grows["pixiv:6"]["evidence"] == "gallery_text_ai"  # caption says AI, so author 55's declared-human work goes too

    # benchmark: every image kept with its own label, forced into test_regression, never capped
    manifest = tmp / "manifest.json"
    manifest.write_text(json.dumps([
        {"key": f"pixiv/10/{p}.png", "work_id": "pixiv:10", "group": "pixiv_human_decl", "label": 0,
         "source": "pixiv", "author": "human", "type": "image/png"} for p in range(40)]))
    bench = list(bd.benchmark_rows(manifest))
    assert len({r["work"] for r in bench}) == 40 and all(r["bench"] == "pixiv:10" for r in bench)
    assert all(bd.split_of(r, set(), False) == "test_regression" for r in bench)
    assert len(bd.cap(bench)) == 40

# civitai: all AI, never val / test_core, held-out authors go to test_civitai
with tempfile.TemporaryDirectory() as tmp:
    cv = pathlib.Path(tmp)
    jsonl(cv / "works.jsonl", [{"id": str(i), "user_id": f"u{i % 40}", "base_model": "Pony", "date": "2024-06-01T00:00:00Z",
                                "file": f"raw/{i}.png"} for i in range(400)])
    crows = list(bd.civitai_rows(cv))
    assert all(r["label"] == "1" and r["evidence"] == "civitai:Pony" for r in crows)
    csplits = {bd.split_of(r, set(), False) for r in crows}
    assert csplits == {"train", "test_civitai"}, csplits

# splits: regression and no_ml are forced; the rest is deterministic
row = {"work": "pixiv:999", "author": "pixiv:1", "core": True}
assert bd.split_of(row, {"pixiv:999"}, False) == "test_regression"
assert bd.split_of({**row, "work": "pixiv:998"}, set(), True) == "test_noml"
assert bd.split_of({**row, "work": "pixiv:998"}, set(), False) == bd.split_of({**row, "work": "pixiv:998"}, set(), False)
splits = [bd.split_of({"work": f"pixiv:{i}", "author": f"pixiv:{i % 200}", "core": True}, set(), False) for i in range(4000)]
share = {s: splits.count(s) / len(splits) for s in set(splits)}
assert 0.08 < share["test_newauthor"] < 0.22 and 0.12 < share["test_core"] < 0.25 and share["train"] > 0.4, share

# caps: core authors keep 30, others 15
many = [{"work": f"w{i}", "author": "core", "core": True} for i in range(50)] + \
       [{"work": f"v{i}", "author": "other", "core": False} for i in range(50)]
kept = bd.cap(many)
assert sum(r["author"] == "core" for r in kept) == 30 and sum(r["author"] == "other" for r in kept) == 15

# collector: 403/429 pause the host and retry instead of skipping; 404 fails at once; success clears strikes
import io  # noqa: E402
import time  # noqa: E402
import urllib.error  # noqa: E402
from unittest import mock  # noqa: E402


class Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def fake(codes):
    def urlopen(req, timeout):
        time.sleep(0.02)  # a real round trip; Windows' 16 ms monotonic tick would otherwise leave a pause looking active
        code = codes.pop(0)
        if code != 200:
            raise urllib.error.HTTPError(req.full_url, code, "x", {}, None)
        return Resp(b'{"error": false, "body": {}}')
    return urlopen


with tempfile.TemporaryDirectory() as tmp:
    c = collect_pixiv.Collector(pathlib.Path(tmp), 0, workers=4)
    c.BACKOFF = 0.01
    with mock.patch.object(collect_pixiv.urllib.request, "urlopen", fake([403, 429, 200])):
        assert c._json("/illust/1") == {}
    assert c.strikes["www.pixiv.net"] == 0 and c.pause["www.pixiv.net"] > 0
    with mock.patch.object(collect_pixiv.urllib.request, "urlopen", fake([404])):
        try:
            c._get(collect_pixiv.API + "/illust/2")
            raise AssertionError("404 should raise")
        except urllib.error.HTTPError as e:
            assert e.code == 404
    with mock.patch.object(collect_pixiv.urllib.request, "urlopen", fake([403] * 5)):
        assert c.work("3") is False and "3" in c.skipped  # blocked after every retry: skipped, logged
    assert c.strikes["www.pixiv.net"] == 4
    assert c._each(lambda x: x % 2, range(10)) == 5
    assert c._each(lambda x: None, range(3)) == 0  # describe's worker returns nothing
print("ok")
