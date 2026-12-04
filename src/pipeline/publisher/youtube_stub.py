from ..files import PipelineError
from .base import Publisher, UploadRequest


class YouTubePublisher(Publisher):
    def publish(self, request: UploadRequest) -> str:
        raise PipelineError("Автопубликация YouTube зарезервирована для следующего этапа")
