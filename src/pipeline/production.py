"""Stage plan shared by the CLI and the press desk."""

from .audio_stage import AUDIO_STAGES
from .editor_review import EDITOR_STAGE
from .files import PipelineError
from .footage_stage import FOOTAGE_STAGES
from .render import RENDER_STAGE
from .runner import CORE_STAGES, Stage
from .script_writer import SCRIPT_STAGES

STAGES = (*CORE_STAGES, *SCRIPT_STAGES, *FOOTAGE_STAGES, *AUDIO_STAGES, EDITOR_STAGE, RENDER_STAGE)


def pipeline_stages(through: str | None = None) -> tuple[Stage, ...]:
    if through is None:
        return STAGES
    for index, stage in enumerate(STAGES):
        if stage.name == through:
            return STAGES[:index + 1]
    raise PipelineError(f"Неизвестный этап: {through}")
