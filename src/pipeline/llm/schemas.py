"""Schemas shared by the script writer, fact guard, and editorial reviews."""

import re
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..brief_loader import Language

Text = Annotated[str, Field(min_length=1)]
Score = Annotated[int, Field(ge=1, le=10)]
Delivery = Literal["informative", "reassuring", "urgent", "reflective"]
Illustration = Literal["distance", "shelter", "dog", "card", "end_call", "phone",
                       "laundry", "bowl", "fridge", "shower", "tap"]


class Payload(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class EditorialAccent(Payload):
    kind: Literal["title", "date", "stat", "steps", "compare", "document", "key_message"]
    heading: str = Field(min_length=1, max_length=85)
    value: str = Field(default="", max_length=64)
    detail: str = Field(default="", max_length=110)
    rows: list[Annotated[str, Field(min_length=1, max_length=66)]] = Field(default_factory=list, max_length=4)
    evidence: str = Field(default="", max_length=500)
    # The page the evidence is quoted from; the plate credits it, not the brief's own source.
    source: str = Field(default="", max_length=300)

    @model_validator(mode="after")
    def validate_content(self) -> Self:
        if self.source and not re.fullmatch(r"https?://[^\s/]+\S*", self.source):
            raise ValueError("Источник плашки должен быть ссылкой на страницу")
        if self.kind in {"date", "stat"} and not all((self.value, self.detail, self.evidence)):
            raise ValueError("Для даты или числа нужны значение, контекст и точная цитата из источника")
        if self.kind == "document" and (not self.evidence or len(self.evidence) > 220):
            raise ValueError("Фрагмент документа требует короткой точной цитаты")
        if self.kind in {"steps", "compare"} and (
            len(self.rows) < 2 or self.kind == "compare" and (len(self.rows) != 2 or not self.evidence)
        ):
            raise ValueError("Укажите подтверждённые шаги или две сопоставимые позиции")
        return self


class Scene(Payload):
    voiceover: Text
    on_screen_text: Text
    visual_intent: Text
    mood: Text = "news"
    delivery: Delivery | None = None
    chapter: int | None = Field(default=None, ge=1, le=16)
    takeaway: str = ""
    role: Literal["opening", "point", "example", "recap", "closing"] = "point"
    visual_mode: Literal["footage", "graphics"] = "footage"
    illustration: Illustration | None = None
    accent: EditorialAccent | None = None

    @model_validator(mode="after")
    def short_screen_text(self) -> Self:
        if len(self.on_screen_text.split()) > 5:
            raise ValueError("Экранный текст сцены ограничен пятью словами")
        return self


class StoryAngle(Payload):
    opening: Text
    question: Text
    turning_point: Text
    payoff: Text
    evidence: list[Text] = Field(max_length=3)


class StoryPlan(Payload):
    angles: list[StoryAngle] = Field(min_length=3, max_length=3)
    selected: int = Field(ge=0, le=2)
    reason: Text


class Version(Payload):
    language: Language
    hook_options: list[Text] = Field(min_length=3, max_length=3)
    scenes: list[Scene] = Field(min_length=4, max_length=16)
    cta: Text
    title: str = Field(min_length=1, max_length=70)
    description: Text
    hashtags: list[Text]

    @model_validator(mode="after")
    def short_hooks(self) -> Self:
        for hook in self.hook_options:
            # A dash between two phrases is punctuation, not a word.
            words = [token for token in hook.split() if any(char.isalnum() for char in token)]
            if len(words) > 6:
                raise ValueError(f"Хук «{hook}» ({self.language}): {len(words)} слов, допустимо не больше шести")
        if len({hook.casefold() for hook in self.hook_options}) != 3:
            raise ValueError("Хуки должны различаться")
        if self.language == "uz":
            text = " ".join([*self.hook_options, self.title, self.cta, self.description, *[
                f"{scene.voiceover} {scene.on_screen_text}" for scene in self.scenes
            ]])
            if re.search(r"[А-Яа-яЁёЎўҚқҒғҲҳ]", text):
                raise ValueError("Узбекскую версию нужно писать латиницей")
        return self


class Script(Payload):
    category: Literal["social", "policy"]
    category_reason: Text
    duration_sec: int = Field(ge=30, le=120)
    duration_reason: Text
    versions: list[Version] = Field(min_length=1, max_length=2)

    @model_validator(mode="after")
    def aligned_versions(self) -> Self:
        if len({version.language for version in self.versions}) != len(self.versions):
            raise ValueError("Повтор языковой версии")
        if len({len(version.scenes) for version in self.versions}) != 1:
            raise ValueError("Языковые версии должны иметь одинаковое число сцен")
        chapters = [[scene.chapter for scene in version.scenes] for version in self.versions]
        if any(chapter != chapters[0] for chapter in chapters):
            raise ValueError("Порядок разделов должен совпадать в языковых версиях")
        plans = [[(s.role, s.visual_mode, s.illustration) for s in v.scenes] for v in self.versions]
        if any(plan != plans[0] for plan in plans):
            raise ValueError("План сцен и иллюстрации должны совпадать в языковых версиях")
        if any(chapters[0]):
            steps = [step for step in chapters[0] if step is not None]
            if len(steps) != len(chapters[0]) or sorted(steps) != steps or set(steps) != set(
                range(1, max(steps) + 1)
            ):
                raise ValueError("Номера разделов должны идти подряд, начиная с первого")
        return self


class Claim(Payload):
    language: Language
    claim: Text
    classification: Literal["supported", "general_knowledge", "unsupported", "not_factual"]
    location: str = ""
    evidence: str = ""


class FactReport(Payload):
    claims: list[Claim]


class Criterion(Payload):
    criterion: Text
    score: Score
    reason: Text


class SceneReview(Payload):
    scene: int = Field(ge=1, le=16)
    outcome: Literal["pass", "repetition", "visual_mismatch", "weak"]
    evidence: Text
    visual_evidence: str = ""
    correction: str = ""
    repeats_scene: int | None = Field(default=None, ge=1, le=16)


class TransitionReview(Payload):
    into_scene: int = Field(ge=2, le=16)
    previous_quote: Text
    next_quote: Text
    outcome: Literal["pass", "weak"]
    reason: Text


class StoryReview(Payload):
    payoff_scene: int = Field(ge=1, le=16)
    payoff_quote: Text
    outcome: Literal["pass", "weak"]
    reason: Text
    language_note: Text


class LanguageAudit(Payload):
    language: Language
    selected_hook: int = Field(ge=0, le=2)
    hook_reason: Text
    scores: list[Criterion]
    corrections: list[Text]
    scenes: list[SceneReview] = Field(default_factory=list)
    transitions: list[TransitionReview] = Field(default_factory=list)
    story: StoryReview | None = None


class ScriptReview(Payload):
    languages: list[LanguageAudit]


class Revision(Payload):
    scene: int = Field(ge=1)
    issue: Text
    action: Literal["replace_clip", "hook", "pace", "captions", "music"]


class VisualReview(Payload):
    scores: list[Criterion]
    revisions: list[Revision]
    scenes: list[SceneReview] = Field(default_factory=list)


class FrameReview(Payload):
    frame: int = Field(ge=0)
    outcome: Literal["pass", "revise"]
    observation: Text
    defects: list[Literal["unsafe_text", "text_overlap", "poor_crop", "generic_template",
                          "distracting_branding", "wrong_context", "irrelevant_image", "stalled_or_repeated"]]
    correction: str = ""


class CompositionReview(Payload):
    frames: list[FrameReview]


class FinalVisualReview(VisualReview, CompositionReview):
    pass
