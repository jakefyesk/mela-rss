"""Local .melarecipe files -> rehost recipes (the "Cooking" project source).

Recipes written outside the crawl (by hand, or by Claude in the Cooking
project) are committed as Mela's own ``.melarecipe`` JSON files into a folder in
this repo (``seed_dir`` in sources.yaml). Each build turns every file into a
rehosted page with clean Recipe JSON-LD, a per-source feed item, and a
downloadable copy of the ``.melarecipe`` so it can also be opened straight in
Mela from Safari / Files.

Unlike the crawl sources these files are local and cheap to read, and they are
meant to be edited, so the adapter sets ``refresh_known``: the build
re-processes every file each run and an edited file republishes its page. The
feed ``<guid>`` is keyed on the file's Mela ``id`` (not its title or filename),
so renaming a file or retitling a recipe never makes it look new.

Field mapping follows Mela's file format (https://mela.recipes/fileformat/).
Two optional, non-Mela keys are also understood:
  * ``imageUrl``  – an http(s) image to self-host when ``images`` is empty;
  * ``date``      – Mela's own seconds-since-2001 timestamp, used as the
                    publish date (falls back to the file's mtime).
"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .. import normalize
from ..config import SourceConfig
from ..models import Mode, Recipe

log = logging.getLogger("melarss")

_REPO = Path(__file__).resolve().parent.parent.parent.parent
_MELA_EPOCH = datetime(2001, 1, 1, tzinfo=timezone.utc)

_DUR_RX = re.compile(
    r"(?P<n>\d+(?:[.,]\d+)?)\s*(?P<u>h(?:ou)?rs?|h|m(?:in(?:ute)?s?)?|d(?:ays?)?)(?![a-z])",
    re.I,
)


def duration_to_iso(value) -> str:
    """'1 hr 20 min' / '45 min' / '2h' / 'PT40M' / 90 -> ISO-8601 ('PT1H20M').
    Unparseable text -> '' (the page still shows the recipe, just untimed)."""
    if value in (None, ""):
        return ""
    if isinstance(value, (int, float)):
        return normalize.iso8601_from_minutes(int(value))
    text = str(value).strip()
    if text.upper().startswith("P"):
        return text.upper()
    minutes = 0.0
    for m in _DUR_RX.finditer(text):
        n = float(m.group("n").replace(",", "."))
        unit = m.group("u").lower()
        if unit.startswith("d"):
            minutes += n * 1440
        elif unit.startswith("h"):
            minutes += n * 60
        else:
            minutes += n
    if not minutes and text.isdigit():
        minutes = float(text)
    return normalize.iso8601_from_minutes(int(round(minutes))) if minutes else ""


def _minutes(iso: str) -> int | None:
    m = re.fullmatch(r"PT(?:(\d+)H)?(?:(\d+)M)?", iso or "")
    if not m or not (m.group(1) or m.group(2)):
        return None
    return int(m.group(1) or 0) * 60 + int(m.group(2) or 0)


def _safe_link(url: str) -> str:
    u = (url or "").strip()
    return u if u[:7].lower() == "http://" or u[:8].lower() == "https://" else ""


class MelarecipeDirAdapter:
    mode = Mode.REHOST
    # Local files are cheap and editable: re-process known refs every build so
    # an edit republishes (see build._process_source).
    refresh_known = True

    def __init__(self, cfg: SourceConfig, http=None) -> None:
        self.cfg = cfg
        self.http = http
        self.name = cfg.name
        self.category = cfg.category
        folder = Path(cfg.seed_dir or f"sources/{cfg.name}")
        self.folder = folder if folder.is_absolute() else _REPO / folder
        self.date_hints: dict[str, datetime] = {}
        self._files: dict[str, Path] = {}
        # dedup_key -> the original file's JSON (images included), so the build
        # can publish a downloadable .melarecipe next to the page.
        self.raw: dict[str, dict] = {}

    def discover(self) -> list[str]:
        self._files, self.date_hints = {}, {}
        if not self.folder.is_dir():
            log.info("[%s] no folder %s; skipping", self.name, self.folder)
            return []
        refs: list[tuple[datetime, str]] = []
        for path in sorted(self.folder.glob("*.melarecipe")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except Exception as exc:  # noqa: BLE001
                log.warning("[%s] unreadable %s: %s", self.name, path.name, exc)
                continue
            rid = str(data.get("id") or "").strip() or path.stem
            ref = f"melarecipe://{rid}"
            if ref in self._files:
                log.warning("[%s] duplicate id %s in %s; skipped", self.name, rid, path.name)
                continue
            self._files[ref] = path
            when = None
            if isinstance(data.get("date"), (int, float)):
                when = _MELA_EPOCH + timedelta(seconds=float(data["date"]))
            if when is None:
                when = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
            self.date_hints[ref] = when
            refs.append((when, ref))
        refs.sort(reverse=True)  # newest first, like every other discovery
        return [r for _, r in refs]

    def fetch_and_parse(self, ref: str) -> Recipe | None:
        path = self._files.get(ref)
        if path is None:
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        title = str(data.get("title") or "").strip()
        if not title:
            return None

        images = [i for i in (data.get("images") or []) if isinstance(i, str) and i]
        image_url = ""
        if images:
            image_url = f"data:image/jpeg;base64,{images[0]}"
        elif _safe_link(data.get("imageUrl") or ""):
            image_url = data["imageUrl"].strip()

        prep = duration_to_iso(data.get("prepTime"))
        cook = duration_to_iso(data.get("cookTime"))
        total = duration_to_iso(data.get("totalTime"))
        cats = data.get("categories") or []
        if isinstance(cats, str):
            cats = [cats]

        recipe = Recipe(
            dedup_key=normalize.make_dedup_key(self.cfg.name, ref),
            source=self.cfg.name,
            source_url=_safe_link(data.get("link") or ""),
            mode=Mode.REHOST,
            category=self.cfg.category,
            saved_via=self.cfg.display_name or "",
            title=title,
            text=str(data.get("text") or "").strip(),
            ingredients=str(data.get("ingredients") or "").strip(),
            instructions=str(data.get("instructions") or "").strip(),
            notes=str(data.get("notes") or "").strip(),
            nutrition=str(data.get("nutrition") or "").strip(),
            yield_=str(data.get("yield") or "").strip(),
            prep_time=prep,
            cook_time=cook,
            total_time=total,
            prep_minutes=_minutes(prep),
            cook_minutes=_minutes(cook),
            total_minutes=_minutes(total),
            categories=[str(c).replace(",", " ").strip() for c in cats if str(c).strip()],
            image_url=image_url,
            author=self.cfg.rehost_author or "",
            published_at=self.date_hints.get(ref),
        )
        self.raw[recipe.dedup_key] = data
        return recipe
