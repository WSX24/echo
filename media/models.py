from datetime import date
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, model_validator

Id = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
Score = Annotated[float, Field(ge=0, le=1)]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Photo(Contract):
    id: Id
    captured_at: AwareDatetime
    quality: Score
    fingerprint: Id
    phash: str = Field(pattern="^[0-9a-f]{16}$")


class Voice(Contract):
    id: Id
    recorded_at: AwareDatetime
    asset_ids: list[Id] = Field(min_length=1)
    binding_source: Literal["auto", "manual"]
    clean_text: str
    summary: str = ""
    keywords: list[str] = []


class Library(Contract):
    id: Id
    name: Id
    assets: list[Photo]
    voices: list[Voice]

    @model_validator(mode="after")
    def references(self):
        for items in (self.assets, self.voices):
            if len({i.id for i in items}) != len(items):
                raise ValueError("duplicate id")
        ids = {a.id for a in self.assets}
        for v in self.voices:
            if not set(v.asset_ids) <= ids:
                raise ValueError("unknown or out-of-library asset")
            if len(set(v.asset_ids)) != len(v.asset_ids):
                raise ValueError("duplicate binding")
        return self


class Entry(Contract):
    time: str = Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    voice_id: Id
    text: Id
    layout: Literal["full", "split", "text"] = Field(
        description="full: single, split: pair. text: text-first single unless it follows the same primary ID and time within a day, then caption only.")
    asset_ids: list[Id] = Field(min_length=1, max_length=2)

    @model_validator(mode="after")
    def layout_matches(self):
        if (self.layout == "split") != (len(self.asset_ids) == 2):
            raise ValueError("split requires exactly two photos")
        return self


class Day(Contract):
    date: date
    entries: list[Entry] = Field(min_length=1)

    @model_validator(mode="after")
    def unique_images(self):
        shown = set()
        primary = None
        for entry in self.entries:
            if entry.layout == "text" and (entry.asset_ids[0], entry.time) == primary:
                continue
            if entry.layout == "text" and entry.asset_ids[0] in shown:
                raise ValueError("shared caption must follow its primary photo")
            if shown.intersection(entry.asset_ids):
                raise ValueError("repeated photo")
            primary = (entry.asset_ids[0], entry.time)
            shown.update(entry.asset_ids)
        return self


class Journal(Contract):
    version: Literal["1.0"] = "1.0"
    library_id: Id
    title: Id
    date_range: tuple[date, date]
    photo_count: int = Field(description="Number of distinct photo IDs")
    voice_count: int
    days: list[Day] = Field(min_length=1)

    @model_validator(mode="after")
    def consistency(self):
        dates = [d.date for d in self.days]
        entries = [e for d in self.days for e in d.entries]
        if dates != sorted(set(dates)) or self.date_range != (dates[0], dates[-1]):
            raise ValueError("invalid dates")
        if len(entries) != self.voice_count or len({e.voice_id for e in entries}) != len(entries):
            raise ValueError("invalid voices")
        if len({i for e in entries for i in e.asset_ids}) != self.photo_count:
            raise ValueError("invalid photo count")
        return self
