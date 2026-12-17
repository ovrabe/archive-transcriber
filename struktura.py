"""Tvar odpovědí, které Claude vrací ke každé straně (dvě volání, viz PageAnalysis a TextEntities).

API zaručí, že odpověď tomuto tvaru odpovídá, takže ji program spolehlivě přečte a uloží.
Co má model do polí psát, je v prompts/kontrola_preklad.md a prompts/udaje.md; popisy tady jsou krátké.
Pole s citací (quote) jsou tu kvůli ověřitelnosti: každý údaj musí jít dohledat v přepisu.

Chybějící údaj je prázdný řetězec, ne null: každá možnost „hodnota, nebo null“ zvětšuje gramatiku,
kterou si API ze schématu sestavuje. Celek přesto přetáhl limit API, proto je rozdělený na dvě volání.
"""
from typing import Literal, Optional

from pydantic import BaseModel, Field


class DateInfo(BaseModel):
    as_written: str = Field(description="datum přesně tak, jak je v listině")
    normalized: str = Field(description="ISO podoba, i neúplná: 1615-02-25, 1615-02 nebo 1615")
    meaning: str = Field(description="k čemu se datum vztahuje, česky")
    quote: str
    uncertain: bool


class Person(BaseModel):
    name_as_written: str
    name_normalized: str = Field(description="sjednocená podoba jména pro rejstřík")
    role: Literal["pisatel", "adresát", "zmíněný", "svědek", "jiná"]
    title_or_function: str
    quote: str
    uncertain: bool


class Place(BaseModel):
    name_as_written: str
    name_modern: str = Field(description="dnešní název, případně i v dnešním jazyce země")
    role: Literal["místo vydání", "zmíněné"]
    quote: str
    uncertain: bool


class Organization(BaseModel):
    name_as_written: str
    name_normalized: str
    quote: str


class Amount(BaseModel):
    as_written: str
    value: Optional[float] = Field(description="hodnota jako číslo, např. 60 U = 60000")
    currency: str
    meaning: str = Field(description="za co nebo komu, česky")
    quote: str
    uncertain: bool


class Relation(BaseModel):
    subject: str
    subject_type: Literal["person", "place", "organization"]
    predicate: str = Field(description="stručný vztah česky, např. dluží 40 000 zl.")
    object: str
    object_type: Literal["person", "place", "organization"]
    quote: str
    uncertain: bool


class DisputedReading(BaseModel):
    line: str
    gemini_reading: str
    claude_reading: str
    reason: str


class VisibleArchivalData(BaseModel):
    archive_stamp: str
    call_number: str
    folio: str


class PhysicalFeatures(BaseModel):
    document_form: Literal["originál", "koncept", "opis", "nejasné"]
    autograph_signature: Literal["ano", "ne", "nejasné"]
    hands_count: int = Field(description="0 = nelze určit")
    # Volné poznámky v jednom poli: osm samostatných polí přetáhlo limit složitosti schématu v API.
    other_features: str = Field(description="pečeť, marginálie, dorzální poznámky, škrty a vpisky")


class PhotoQuality(BaseModel):
    readability: Literal["dobrá", "částečná", "špatná"]
    issues: list[Literal["uříznutý text", "rozmazané", "otočené", "odlesk", "stín", "nízké rozlišení", "jiné"]]
    note: str = Field(description="co přesně je potřeba znovu vyfotit")


class PageAnalysis(BaseModel):
    """Volání s fotkou: jen to, k čemu je potřeba vidět obraz."""
    corrected_transcription: str
    expanded_transcription: str
    translation_cs: str
    disputed_readings: list[DisputedReading]
    summary_cs: str = Field(description="regest")
    language: str
    script: str
    document_type: str
    continuity: Literal["celá listina", "začátek", "pokračování", "konec", "nejasné"]
    visible_archival_data: VisibleArchivalData
    physical_features: PhysicalFeatures
    photo_quality: PhotoQuality


class TextEntities(BaseModel):
    """Volání jen nad textem: údaje, které stačí vyčíst z opraveného přepisu. Levné a opakovatelné."""
    document_date: DateInfo = Field(description="prázdné as_written, když datum na stránce není")
    place_of_issue: Place = Field(description="prázdné name_as_written, když místo na stránce není")
    persons: list[Person]
    places: list[Place]
    organizations: list[Organization]
    dates_mentioned: list[DateInfo]
    amounts: list[Amount]
    topics: list[str]
    relations: list[Relation]


class TransliterationAnalysis(BaseModel):
    """Úsporné volání s fotkou pro režim --jen-prepis: kontrola transliterace bez překladu a regestu."""
    corrected_transcription: str
    expanded_transcription: str
    disputed_readings: list[DisputedReading]
    language: str
    script: str
    photo_quality: PhotoQuality

    def to_page_analysis(self) -> PageAnalysis:
        """Převede lehkou odpověď na jednotný PageAnalysis, aby fungovaly všechny exporty i prohlížeč."""
        return PageAnalysis(
            corrected_transcription=self.corrected_transcription,
            expanded_transcription=self.expanded_transcription,
            translation_cs="",
            disputed_readings=self.disputed_readings,
            summary_cs="",
            language=self.language,
            script=self.script,
            document_type="transliterace",
            continuity="nejasné",
            visible_archival_data=VisibleArchivalData(archive_stamp="", call_number="", folio=""),
            physical_features=PhysicalFeatures(
                document_form="nejasné", autograph_signature="nejasné", hands_count=0, other_features=""
            ),
            photo_quality=self.photo_quality,
        )


def empty_entities() -> TextEntities:
    """Prázdná struktura entit pro režim --jen-prepis (krok 3 se nevolá)."""
    return TextEntities(
        document_date=DateInfo(as_written="", normalized="", meaning="", quote="", uncertain=False),
        place_of_issue=Place(name_as_written="", name_modern="", role="místo vydání", quote="", uncertain=False),
        persons=[],
        places=[],
        organizations=[],
        dates_mentioned=[],
        amounts=[],
        topics=[],
        relations=[],
    )
