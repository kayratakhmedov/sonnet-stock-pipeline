"""Stage plan shared by the CLI and the press desk."""

from .approval_telegram import TELEGRAM_STAGE
from .audio_stage import AUDIO_STAGES
from .editor_review import EDITOR_STAGE
from .files import PipelineError
from .final_audit import FINAL_AUDIT_STAGE
from .footage_stage import FOOTAGE_STAGES
from .packager import PACKAGE_STAGE
from .qc import QC_STAGE
from .render import RENDER_STAGE
from .runner import CORE_STAGES, Stage
from .script_writer import SCRIPT_STAGES

STAGES = (*CORE_STAGES, *SCRIPT_STAGES, *FOOTAGE_STAGES, *AUDIO_STAGES, EDITOR_STAGE, RENDER_STAGE,
          QC_STAGE, FINAL_AUDIT_STAGE, PACKAGE_STAGE, TELEGRAM_STAGE)


def pipeline_stages(through: str | None = None) -> tuple[Stage, ...]:
    if through is None:
        return STAGES
    for index, stage in enumerate(STAGES):
        if stage.name == through:
            return STAGES[:index + 1]
    raise PipelineError(f"Неизвестный этап: {through}")
