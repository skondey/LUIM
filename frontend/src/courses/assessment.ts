/**
 * Season projects (assessments/sNN-project.json) and the capstone (assessments/capstone.json).
 *
 * Stored fields: id, kind ("season_project" | "capstone"), course_slug, season_number,
 * title, brief, milestones[{id, title, description, learning_outcome_ids}], deliverables[],
 * rubric[{criterion, points, keywords, learning_outcome_id}], learning_outcome_ids,
 * practice_modality, has_reference_solution, review_required, review_reason.
 * Reference solutions live under assessments/solutions/ (admin-only) and are never loaded here.
 */

export interface AssessmentTask {
  id: string;
  title: string;
  description: string;
}

export interface AssessmentCriterion {
  criterion: string;
  points?: number;
}

export interface Assessment {
  id: string;
  kind: 'season_project' | 'capstone' | string;
  title: string;
  brief: string;
  tasks: AssessmentTask[];
  deliverables: string[];
  rubric: AssessmentCriterion[];
  totalPoints: number;
}

type Raw = Record<string, unknown>;
const isObj = (v: unknown): v is Raw => typeof v === 'object' && v !== null && !Array.isArray(v);
const str = (v: unknown): string | undefined => (typeof v === 'string' && v.trim() ? v : undefined);

export function normalizeAssessment(raw: unknown): Assessment | null {
  if (!isObj(raw)) return null;
  const taskList = Array.isArray(raw.milestones) ? raw.milestones : Array.isArray(raw.tasks) ? raw.tasks : [];
  const tasks = taskList.flatMap((m, i): AssessmentTask[] => {
    if (typeof m === 'string') return m.trim() ? [{ id: `t${i + 1}`, title: m, description: '' }] : [];
    if (!isObj(m)) return [];
    const title = str(m.title) ?? `Task ${i + 1}`;
    return [{ id: str(m.id) ?? `t${i + 1}`, title, description: str(m.description) ?? '' }];
  });
  const rubric = (Array.isArray(raw.rubric) ? raw.rubric : []).flatMap((r): AssessmentCriterion[] => {
    if (typeof r === 'string') return r.trim() ? [{ criterion: r }] : [];
    if (!isObj(r) || !str(r.criterion)) return [];
    return [{ criterion: String(r.criterion), points: typeof r.points === 'number' ? r.points : undefined }];
  });
  const deliverables = Array.isArray(raw.deliverables)
    ? raw.deliverables.filter((d): d is string => typeof d === 'string' && !!d.trim())
    : [];
  return {
    id: str(raw.id) ?? '',
    kind: str(raw.kind) ?? 'season_project',
    title: str(raw.title) ?? 'Project',
    brief: str(raw.brief) ?? '',
    tasks,
    deliverables,
    rubric,
    totalPoints: rubric.reduce((sum, r) => sum + (r.points ?? 0), 0),
  };
}

export function seasonProjectPath(season: number): string {
  return `assessments/s${String(season).padStart(2, '0')}-project.json`;
}

export const CAPSTONE_PATH = 'assessments/capstone.json';
