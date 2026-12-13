"""Update 13: one bad title no longer blocks a batch; history and briefings get Dutch titles."""
import dataclasses
import json

from conftest import make_item

from otasec import classify, pipeline
from otasec.build import build_site, view_briefing
from otasec.llm import LLMError
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Europe/Amsterdam")


def _model(bad_ids=(), calls=None):
    """Fake complete_json: fails any request that contains one of bad_ids."""
    def fake(api_key, model, system, user, schema, **kw):
        sent = json.loads(user)
        if calls is not None:
            calls.append([s["id"] for s in sent])
        if any(s["id"] in bad_ids for s in sent):
            raise LLMError("request refused")
        return {"results": [{"id": s["id"], "title_nl": f"NL {s['title']}"} for s in sent]}
    return fake


def test_bad_title_is_isolated_and_others_still_translate(monkeypatch):
    items = [make_item(n, title=f"Title {n}", published=f"2026-12-{10 + n % 9:02d}T10:00:00Z")
             for n in range(1, 41)]
    calls = []
    monkeypatch.setattr(classify, "complete_json", _model(bad_ids={"id7"}, calls=calls))
    done = classify.translate_titles(items, "key", "m", target="nl")
    assert done == 39
    bad = next(i for i in items if i["id"] == "id7")
    assert "title_nl" not in bad and bad["title_fail"] == {"nl": 1}
    assert all(i.get("title_nl") == f"NL {i['title']}" for i in items if i["id"] != "id7")
    assert max(len(c) for c in calls) <= 20          # smaller batches than before (40)
    assert ["id7"] in calls                           # bisected down to the single bad title


def test_failing_title_is_given_up_after_three_runs(monkeypatch):
    bad = make_item(1)
    calls = []
    monkeypatch.setattr(classify, "complete_json", _model(bad_ids={"id1"}, calls=calls))
    for _ in range(5):
        classify.translate_titles([bad], "key", "m", target="nl")
    assert len(calls) == classify.TITLE_GIVE_UP == 3
    assert bad["title_fail"]["nl"] == 3 and "title_nl" not in bad


def test_history_is_translated_too(monkeypatch, cfg, store):
    old = make_item(1, title="October story", published="2026-10-16T10:00:00Z")
    new = make_item(2, title="December story")
    store.save_items([old, new], 10_000)
    store.save_health({"sources": {}, "state": {}})
    monkeypatch.setattr(classify, "complete_json", _model())
    pipeline.run(dataclasses.replace(cfg, anthropic_key="key"), fetch=False, do_briefing=False, build=False)
    by_id = {i["id"]: i for i in store.load_items()}
    assert by_id["id1"]["title_nl"] == "NL October story"
    assert by_id["id2"]["title_nl"] == "NL December story"


def test_briefing_sources_get_translated_tooltips(monkeypatch, cfg, store):
    en = make_item(1, title="Water utility hit by ransomware")
    nl = make_item(2, lang="nl", title="Lek in PLC verholpen")
    en["title_nl"] = "Waterbedrijf getroffen door ransomware"
    nl["title_en"] = "PLC flaw fixed"
    store.save_items([en, nl], 60)
    store.save_health({"sources": {}, "state": {}})
    story = {"sources": [{"id": "id1", "name": "Source A", "url": en["url"], "title": en["title"]},
                         {"id": "id2", "name": "Source B", "url": nl["url"], "title": nl["title"]}],
             "source_count": 2, "x_mentions": 0, "cves": [],
             "i18n": {l: {"heading": "Kop", "summary": "Samenvatting.", "takeaway": "Doe iets."} for l in ("en", "nl")}}
    store.save_briefing({"date": "2026-10-20", "published": "2026-10-20T05:00:00Z", "model": "m",
                         "item_count": 2, "i18n": {l: {"title": "", "intro": "Intro."} for l in ("en", "nl")},
                         "stories": [story]})

    changed = classify.annotate_briefing_titles(store.load_briefings(), store.load_items())
    assert len(changed) == 1
    srcs = changed[0]["stories"][0]["sources"]
    assert srcs[0]["title_nl"] == "Waterbedrijf getroffen door ransomware" and "title_en" not in srcs[0]
    assert srcs[1]["title_en"] == "PLC flaw fixed" and "title_nl" not in srcs[1]
    store.save_briefing(changed[0])
    # Running again changes nothing.
    assert classify.annotate_briefing_titles(store.load_briefings(), store.load_items()) == []

    b = store.load_briefing("2026-10-20")
    nl_links = [l["title"] for s in view_briefing(b, "nl", TZ)["stories"][0]["sources"] for l in s["links"]]
    en_links = [l["title"] for s in view_briefing(b, "en", TZ)["stories"][0]["sources"] for l in s["links"]]
    assert nl_links == ["Waterbedrijf getroffen door ransomware", "Lek in PLC verholpen"]
    assert en_links == ["Water utility hit by ransomware", "PLC flaw fixed"]

    build_site(cfg, store)
    page = (cfg.dist_dir / "nl" / "briefing" / "2026-10-20" / "index.html").read_text()
    assert 'title="Waterbedrijf getroffen door ransomware"' in page


def test_pipeline_annotates_briefings_after_translation(monkeypatch, cfg, store):
    en = make_item(1, title="PLC flaw fixed")
    store.save_items([en], 60)
    store.save_health({"sources": {}, "state": {}})
    store.save_briefing({"date": "2026-12-12", "published": "2026-12-12T05:00:00Z", "model": "m",
                         "item_count": 1, "i18n": {l: {"title": "", "intro": "x"} for l in ("en", "nl")},
                         "stories": [{"sources": [{"id": "id1", "name": "S", "url": en["url"], "title": en["title"]}],
                                      "source_count": 1, "x_mentions": 0, "cves": [],
                                      "i18n": {l: {"heading": "h", "summary": "s", "takeaway": "t"} for l in ("en", "nl")}}]})
    monkeypatch.setattr(classify, "complete_json", _model())
    pipeline.run(dataclasses.replace(cfg, anthropic_key="key"), fetch=False, do_briefing=False, build=False)
    src = store.load_briefing("2026-12-12")["stories"][0]["sources"][0]
    assert src["title_nl"] == "NL PLC flaw fixed"
