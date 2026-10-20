import { describe, expect, it } from 'vitest';
import { normalizeAssessment, seasonProjectPath } from './assessment';
import { assetPathSet, normalizeAssetPath } from './assets';
import { quizPathForSeason } from './quiz';

describe('asset paths', () => {
  it('normalises keys, prefixes and separators', () => {
    expect(normalizeAssetPath('quizzes/s01-quiz.json', 'docker')).toBe('quizzes/s01-quiz.json');
    expect(normalizeAssetPath('courses/docker/quizzes/s01-quiz.json', 'docker')).toBe('quizzes/s01-quiz.json');
    expect(normalizeAssetPath('/quizzes\\s01-quiz.json', 'docker')).toBe('quizzes/s01-quiz.json');
    expect(normalizeAssetPath('./videos//s01e01.mp4', 'docker')).toBe('videos/s01e01.mp4');
  });

  it('builds a lookup set the quiz gate can use (GET /api/courses/{slug} shape)', () => {
    const set = assetPathSet(
      [
        { key: 'courses/docker/quizzes/s01-quiz.json', path: 'quizzes/s01-quiz.json' },
        { key: 'courses/docker/sandboxes/s01e03.json', path: '' },
      ],
      'docker',
    );
    expect(set.has(quizPathForSeason(1))).toBe(true);
    expect(set.has('sandboxes/s01e03.json')).toBe(true);
  });
});

describe('normalizeAssessment', () => {
  it('maps a season project (assessments/s01-project.json shape)', () => {
    const a = normalizeAssessment({
      id: 's01-project',
      kind: 'season_project',
      season_number: 1,
      title: 'Season 1 project: Docker Basics and Installation',
      brief: 'Build a short Docker starter guide for a new teammate.',
      milestones: [{ id: 'm1', title: 'Explain Docker', description: 'Write 3-5 sentences.', learning_outcome_ids: ['lo-what-is-docker'] }],
      deliverables: ['docker-guide.md with four sections'],
      rubric: [
        { criterion: 'Explains what Docker packages', points: 4, keywords: ['containers'] },
        { criterion: 'Compares containers and VMs', points: 3, keywords: [] },
      ],
      has_reference_solution: true,
    });
    expect(a).toEqual({
      id: 's01-project',
      kind: 'season_project',
      title: 'Season 1 project: Docker Basics and Installation',
      brief: 'Build a short Docker starter guide for a new teammate.',
      tasks: [{ id: 'm1', title: 'Explain Docker', description: 'Write 3-5 sentences.' }],
      deliverables: ['docker-guide.md with four sections'],
      rubric: [
        { criterion: 'Explains what Docker packages', points: 4 },
        { criterion: 'Compares containers and VMs', points: 3 },
      ],
      totalPoints: 7,
    });
    expect(normalizeAssessment(null)).toBeNull();
    expect(seasonProjectPath(3)).toBe('assessments/s03-project.json');
  });
});
