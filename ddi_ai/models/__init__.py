"""Pydantic domain models. ORM tables live in ``ddi_ai.db.tables``."""

from ddi_ai.models.course import (
    Capstone,
    Course,
    LearningOutcome,
    Lesson,
    LessonAssets,
    Project,
    Quiz,
    QuizQuestion,
    Season,
    Thumbnail,
)
from ddi_ai.models.run import Checkpoint, GenerationRun, LogEntry
from ddi_ai.models.voice import (
    ConsentRecord,
    ConsentScope,
    LiveVerification,
    VerificationChallenge,
    VoiceProfile,
)

__all__ = [
    "Capstone",
    "Checkpoint",
    "ConsentRecord",
    "ConsentScope",
    "Course",
    "GenerationRun",
    "LearningOutcome",
    "Lesson",
    "LessonAssets",
    "LiveVerification",
    "LogEntry",
    "Project",
    "Quiz",
    "QuizQuestion",
    "Season",
    "Thumbnail",
    "VerificationChallenge",
    "VoiceProfile",
]
