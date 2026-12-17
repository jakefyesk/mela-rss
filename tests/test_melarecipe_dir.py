"""melarecipe_dir: a folder of Mela .melarecipe files -> rehost recipes."""

from __future__ import annotations

import base64
import json

import pytest

from conftest import tiny_png
from melarss import build
from melarss.config import SourceConfig
from melarss.discovery.melarecipe_dir import MelarecipeDirAdapter, duration_to_iso
from melarss.models import Category, Mode


@pytest.mark.parametrize(
    "value,expected",
    [
        ("15 min", "PT15M"),
        ("1 hr 20 min", "PT1H20M"),
        ("2 hours", "PT2H"),
        ("1h30m", "PT1H30M"),
        ("PT40M", "PT40M"),
        (90, "PT1H30M"),
        ("45", "PT45M"),
        ("", ""),
        ("overnight", ""),
    ],
)
def test_duration_to_iso(value, expected):
    assert duration_to_iso(value) == expected


def _cfg(folder) -> SourceConfig:
    return SourceConfig(
        name="cooking",
        mode=Mode.REHOST,
        discovery="melarecipe_dir",
        category=Category.RECIPE,
        seed_dir=str(folder),
        display_name="Cooking",
    )


def _write(folder, name, **fields):
    data = {
        "id": "abc-1",
        "title": "Pumpkin Curry",
        "text": "Sweet and savoury",
        "yield": "4 servings",
        "prepTime": "15 min",
        "cookTime": "25 min",
        "totalTime": "40 min",
        "categories": ["Thai", "Curry"],
        "link": "https://example.com/curry",
        "ingredients": "# Curry\n1 cup pumpkin\n1 cup coconut milk",
        "instructions": "Simmer.\nServe.",
        "notes": "Taste first.",
        "images": [],
        **fields,
    }
    (folder / name).write_text(json.dumps(data), encoding="utf-8")


def test_discover_and_parse(tmp_path):
    _write(tmp_path, "a.melarecipe")
    (tmp_path / "broken.melarecipe").write_text("{not json", encoding="utf-8")
    ad = MelarecipeDirAdapter(_cfg(tmp_path))
    refs = ad.discover()
    assert refs == ["melarecipe://abc-1"]
    r = ad.fetch_and_parse(refs[0])
    assert r.title == "Pumpkin Curry"
    assert (r.prep_time, r.cook_time, r.total_time) == ("PT15M", "PT25M", "PT40M")
    assert r.mela_categories() == ["Cooking", "Thai", "Curry"]
    assert r.ingredients.startswith("# Curry")
    assert r.source_url == "https://example.com/curry"
    assert r.published_at is not None


def test_guid_follows_id_not_title(tmp_path):
    _write(tmp_path, "a.melarecipe")
    ad = MelarecipeDirAdapter(_cfg(tmp_path))
    key1 = ad.fetch_and_parse(ad.discover()[0]).dedup_key
    _write(tmp_path, "a.melarecipe", title="Renamed Curry")
    key2 = ad.fetch_and_parse(ad.discover()[0]).dedup_key
    assert key1 == key2


def test_duplicate_ids_kept_once(tmp_path):
    _write(tmp_path, "a.melarecipe")
    _write(tmp_path, "b.melarecipe", title="Other")
    assert len(MelarecipeDirAdapter(_cfg(tmp_path)).discover()) == 1


def test_unsafe_link_dropped(tmp_path):
    _write(tmp_path, "a.melarecipe", link="javascript:alert(1)")
    ad = MelarecipeDirAdapter(_cfg(tmp_path))
    assert ad.fetch_and_parse(ad.discover()[0]).source_url == ""


def test_build_publishes_page_download_and_refreshes_edits(tmp_path):
    seeds = tmp_path / "seeds"
    seeds.mkdir()
    img = base64.b64encode(tiny_png()).decode("ascii")
    _write(seeds, "a.melarecipe", images=[img])
    sources = tmp_path / "sources.yaml"
    sources.write_text(
        "sources:\n"
        "  - name: cooking\n"
        "    mode: rehost\n"
        "    discovery: melarecipe_dir\n"
        f"    seed_dir: \"{seeds}\"\n"
        "    display_name: Cooking\n",
        encoding="utf-8",
    )
    docs, catalog = tmp_path / "docs", tmp_path / "catalog.json"
    base = "https://x.example/mela-rss"
    build.run(str(sources), str(docs), str(catalog), base)

    pages = list((docs / "recipes" / "cooking").glob("*.html"))
    assert len(pages) == 1
    html = pages[0].read_text(encoding="utf-8")
    assert '"recipeCategory"' in html and "Cooking" in html
    assert ".melarecipe" in html  # download link on the page
    assert list((docs / "recipes" / "cooking" / "img").glob("*.jpg"))  # base64 image self-hosted
    dl = json.loads(pages[0].with_suffix(".melarecipe").read_text(encoding="utf-8"))
    assert dl["id"] == "abc-1" and dl["images"]
    feed = (docs / "feeds" / "cooking.xml").read_text(encoding="utf-8")
    assert "Pumpkin Curry" in feed and "<category>Cooking</category>" in feed

    # An edited file republishes on the next build (same guid, new content).
    _write(seeds, "a.melarecipe", images=[img], notes="Add more lime.")
    build.run(str(sources), str(docs), str(catalog), base)
    pages = list((docs / "recipes" / "cooking").glob("*.html"))
    assert len(pages) == 1
    assert "Add more lime." in pages[0].read_text(encoding="utf-8")
