"""Assessments: quiz models, generation, validation and scoring (task 22)."""

from ddi_ai.assessment.models import (
    AssessmentQuiz,
    CoverageReport,
    Milestone,
    ProjectSpec,
    Question,
    ReferenceSolution,
    RubricCriterion,
    SourceCitation,
    coverage_report,
)
from ddi_ai.assessment.quiz_generator import (
    LessonMaterial,
    QuizGenerationError,
    QuizGenerator,
    QuizIssue,
    QuizResult,
    QuizScore,
    arrange_questions,
    load_quiz,
    save_quiz,
    score_quiz,
    validate_quiz,
)

__all__ = [
    "AssessmentQuiz",
    "CoverageReport",
    "LessonMaterial",
    "Milestone",
    "ProjectSpec",
    "Question",
    "QuizGenerationError",
    "QuizGenerator",
    "QuizIssue",
    "QuizResult",
    "QuizScore",
    "ReferenceSolution",
    "RubricCriterion",
    "SourceCitation",
    "arrange_questions",
    "coverage_report",
    "load_quiz",
    "save_quiz",
    "score_quiz",
    "validate_quiz",
]
