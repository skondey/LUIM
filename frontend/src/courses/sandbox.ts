/**
 * Practice-lab view model for sandboxes/<lesson_id>.json (SandboxSpec, ddi_ai/sandbox/models.py).
 *
 * Stored fields: schema_version, lesson_id, title, environment, image,
 * starter_files[{path, content, executable}], tasks[{id, title, instruction, hints[], validator_id}],
 * validators[{id, filename, content, timeout_seconds}], reference_solution, resources,
 * ttl_minutes, allow_egress, requires_dind, registry, read_only_rootfs, source, notes.
 *
 * The view model deliberately drops `reference_solution` and validator script bodies:
 * learners only see what each check verifies (taken from the validator's passing
 * check messages, or an explicit `description` when a spec has one).
 */

export interface LabStarterFile {
  path: string;
  content: string;
  executable: boolean;
}

export interface LabTask {
  id: string;
  title: string;
  instruction: string;
  hints: string[];
  /** What the validator for this task verifies (descriptions only). */
  checks: string[];
}

export interface LabResources {
  cpus?: number;
  memoryMb?: number;
}

export interface Lab {
  lessonId: string;
  title: string;
  environment: string;
  image: string;
  tasks: LabTask[];
  starterFiles: LabStarterFile[];
  /** Checks from validators no task points at. */
  otherChecks: string[];
  requiresDind: boolean;
  registry: boolean;
  allowEgress: boolean;
  ttlMinutes?: number;
  resources: LabResources;
  notes: string[];
}

type Raw = Record<string, unknown>;
const isObj = (v: unknown): v is Raw => typeof v === 'object' && v !== null && !Array.isArray(v);
const str = (v: unknown): string | undefined => (typeof v === 'string' && v.trim() ? v : undefined);
const strList = (v: unknown): string[] => (Array.isArray(v) ? v.filter((x): x is string => typeof x === 'string' && !!x.trim()) : []);
const num = (v: unknown): number | undefined => (typeof v === 'number' && Number.isFinite(v) ? v : undefined);

/** Relative, traversal-free path for display and zip entries ("" when unusable). */
export function safeStarterPath(path: string): string {
  return path
    .replace(/\\/g, '/')
    .split('/')
    .filter((seg) => seg !== '' && seg !== '.' && seg !== '..')
    .join('/');
}

/**
 * Human-readable checks a validator performs. Uses `description`/`checks` when the
 * spec provides them, else the success messages of `check <name> true "<message>"`
 * calls in the script (failure messages are skipped: they often spell out the answer).
 */
export function validatorChecks(validator: unknown): string[] {
  if (!isObj(validator)) return [];
  const explicit = [...(str(validator.description) ? [String(validator.description)] : []), ...strList(validator.checks)];
  if (explicit.length) return explicit;
  const script = typeof validator.content === 'string' ? validator.content : typeof validator.script === 'string' ? validator.script : '';
  const out: string[] = [];
  const re = /\bcheck\s+[\w.-]+\s+true\s+"([^"\n]+)"/g;
  for (let m = re.exec(script); m !== null; m = re.exec(script)) {
    const msg = m[1].trim();
    if (msg && !out.includes(msg)) out.push(msg);
  }
  return out;
}

/** Map a stored SandboxSpec to the lab view model. Returns null for non-objects. */
export function normalizeSandbox(raw: unknown): Lab | null {
  if (!isObj(raw)) return null;
  const validators = Array.isArray(raw.validators) ? raw.validators : [];
  const checksById = new Map<string, string[]>();
  for (const v of validators) if (isObj(v) && str(v.id)) checksById.set(String(v.id), validatorChecks(v));

  const used = new Set<string>();
  const tasks: LabTask[] = (Array.isArray(raw.tasks) ? raw.tasks : []).flatMap((t, i): LabTask[] => {
    if (!isObj(t)) return [];
    const instruction = str(t.instruction) ?? str(t.description) ?? '';
    const title = str(t.title) ?? `Task ${i + 1}`;
    const vid = str(t.validator_id);
    if (vid) used.add(vid);
    return [{ id: str(t.id) ?? `task-${i + 1}`, title, instruction, hints: strList(t.hints), checks: vid ? checksById.get(vid) ?? [] : [] }];
  });

  // Specs without `tasks` but with free-form instructions still get numbered steps.
  if (!tasks.length) {
    const instr = raw.instructions;
    const lines = Array.isArray(instr) ? strList(instr) : typeof instr === 'string' ? instr.split('\n').map((l) => l.trim()).filter(Boolean) : [];
    lines.forEach((line, i) => tasks.push({ id: `step-${i + 1}`, title: `Step ${i + 1}`, instruction: line, hints: [], checks: [] }));
  }

  const otherChecks = [...checksById.entries()].filter(([id]) => !used.has(id)).flatMap(([, c]) => c);

  const starterFiles: LabStarterFile[] = (Array.isArray(raw.starter_files) ? raw.starter_files : []).flatMap((f): LabStarterFile[] => {
    if (!isObj(f) || typeof f.path !== 'string' || typeof f.content !== 'string') return [];
    const path = safeStarterPath(f.path);
    return path ? [{ path, content: f.content, executable: f.executable === true }] : [];
  });

  const res: Raw = isObj(raw.resources) ? raw.resources : {};
  return {
    lessonId: str(raw.lesson_id) ?? '',
    title: str(raw.title) ?? 'Practice lab',
    environment: str(raw.environment) ?? 'shell',
    image: str(raw.image) ?? '',
    tasks,
    starterFiles,
    otherChecks,
    requiresDind: raw.requires_dind === true,
    registry: raw.registry === true,
    allowEgress: raw.allow_egress === true,
    ttlMinutes: num(raw.ttl_minutes) ?? num(raw.ttl),
    resources: { cpus: num(res.cpus), memoryMb: num(res.memory_mb) },
    notes: strList(raw.notes),
  };
}

// ----------------------------------------------------------- run commands

export const DIND_IMAGE = 'docker:27-dind';
export const DEFAULT_CLI_IMAGE = 'docker:27-cli';
export const REGISTRY_IMAGE = 'registry:2';
const IMAGE_RE = /^[A-Za-z0-9][A-Za-z0-9._/:@-]{0,254}$/;

export interface RunStep {
  label: string;
  command: string;
}

export interface RunPlan {
  steps: RunStep[];
  cleanup: RunStep[];
  notes: string[];
}

/** Only plain image references go into copy-paste shell commands. */
export function isSafeImage(image: string): boolean {
  return IMAGE_RE.test(image);
}

function containerPrefix(lessonId: string): string {
  const cleaned = lessonId.toLowerCase().replace(/[^a-z0-9-]+/g, '-').replace(/^-+|-+$/g, '');
  return `ddi-lab-${cleaned || 'local'}`;
}

/**
 * Commands that reproduce the lab on the learner's own Docker, mirroring the hosted
 * sandbox (ddi_ai/sandbox/manager.py): the CLI shares the dind daemon's network
 * namespace (DOCKER_HOST=tcp://localhost:2375) and an optional registry:2 sidecar is
 * reachable as registry:5000. `--entrypoint sh` keeps images whose entrypoint is a
 * tool (e.g. alpine/git) usable as a shell.
 */
export function buildRunCommands(lab: Pick<Lab, 'lessonId' | 'image' | 'requiresDind' | 'registry' | 'allowEgress'>): RunPlan {
  const notes = ['Unzip the starter files into an empty folder and run these commands from that folder.'];
  const mount = '-v "$PWD":/workspace -w /workspace';
  const prefix = containerPrefix(lab.lessonId);

  if (!lab.requiresDind) {
    const image = isSafeImage(lab.image) ? lab.image : '<image>';
    const network = lab.allowEgress ? '' : ' --network none';
    if (!lab.allowEgress) notes.push('--network none mirrors the hosted lab, which has no internet access.');
    return {
      steps: [{ label: 'Start a shell in the lab image', command: `docker run --rm -it${network} ${mount} --entrypoint sh ${image}` }],
      cleanup: [],
      notes,
    };
  }

  const cli = isSafeImage(lab.image) ? lab.image : DEFAULT_CLI_IMAGE;
  const dindName = `${prefix}-dind`;
  const steps: RunStep[] = [];
  const cleanup: RunStep[] = [];
  let dindNet = '';
  let dindArgs = '';
  if (lab.registry) {
    const net = `${prefix}-net`;
    const reg = `${prefix}-registry`;
    steps.push({ label: 'Create a private network', command: `docker network create ${net}` });
    steps.push({
      label: 'Start the local registry (reachable as registry:5000)',
      command: `docker run -d --rm --name ${reg} --network ${net} --network-alias registry ${REGISTRY_IMAGE}`,
    });
    dindNet = ` --network ${net}`;
    dindArgs = ' --insecure-registry=registry:5000';
    cleanup.push({ label: 'Stop the containers and remove the network', command: `docker rm -f ${dindName} ${reg} && docker network rm ${net}` });
  } else {
    cleanup.push({ label: 'Stop the Docker daemon container', command: `docker rm -f ${dindName}` });
  }
  steps.push({
    label: 'Start a private Docker daemon (Docker-in-Docker)',
    command: `docker run -d --rm --privileged --name ${dindName}${dindNet} -e DOCKER_TLS_CERTDIR= ${DIND_IMAGE}${dindArgs}`,
  });
  steps.push({
    label: 'Open the lab shell connected to that daemon',
    command: `docker run --rm -it --network container:${dindName} -e DOCKER_HOST=tcp://localhost:2375 ${mount} --entrypoint sh ${cli}`,
  });
  notes.push(
    'The daemon needs a few seconds to start; if docker info fails at first, wait and retry.',
    'Docker-in-Docker needs --privileged. Containers you start inside the lab stay inside that daemon.',
  );
  return { steps, cleanup, notes };
}

// ------------------------------------------------------------------ demos

export interface DemoStatus {
  recorded: boolean;
  commands: string[];
  failedSteps: number;
  reviewRequired: boolean;
  generatedAt?: string;
}

/** Map demos/<lesson_id>/shotlist.json to a short status. */
export function normalizeShotlist(raw: unknown): DemoStatus | null {
  if (!isObj(raw)) return null;
  const shots = Array.isArray(raw.shots) ? raw.shots.filter(isObj) : [];
  const recorded = strList(raw.recorded_commands);
  const commands = recorded.length ? recorded : shots.map((s) => str(s.label)).filter((l): l is string => l !== undefined);
  const failedSteps = shots.filter((s) => s.failed === true || (typeof s.status === 'string' && s.status !== 'ok')).length;
  return {
    recorded: commands.length > 0 || shots.length > 0,
    commands,
    failedSteps,
    reviewRequired: raw.review_required === true,
    generatedAt: str(raw.generated_at),
  };
}

export function sandboxPathForLesson(lessonId: string): string {
  return `sandboxes/${lessonId}.json`;
}

export function shotlistPathForLesson(lessonId: string): string {
  return `demos/${lessonId}/shotlist.json`;
}
