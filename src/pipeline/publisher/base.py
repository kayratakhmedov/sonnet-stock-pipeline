from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Literal


@dataclass(frozen=True)
class UploadRequest:
    video: Path
    title: str
    description: str
    visibility: Literal["private", "unlisted", "public"] = "private"
    made_for_kids: bool = False


class Publisher(ABC):
    @abstractmethod
    def publish(self, request: UploadRequest) -> str:
        pass
