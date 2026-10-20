import { describe, expect, it } from 'vitest';
import {
  buildRunCommands,
  normalizeSandbox,
  normalizeShotlist,
  safeStarterPath,
  sandboxPathForLesson,
  shotlistPathForLesson,
  validatorChecks,
  type Lab,
} from './sandbox';

const CHECK_FN = 'check() {\n  if [ "$2" = true ]; then p=true; else p=false; ALL=false; fi\n}\n';

/** Trimmed copy of storage/courses/docker/sandboxes/s01e03.json. */
const S01E03 = {
  schema_version: 1,
  lesson_id: 's01e03',
  title: 'Verify your Docker installation',
  environment: 'docker',
  image: 'docker:27-cli',
  starter_files: [{ path: 'README.md', content: '# Verify your Docker installation\n', executable: false }],
  tasks: [
    {
      id: 'task_version',
      title: 'Check the Docker client version',
      instruction: 'Run `docker --version` and save the output to `/workspace/version.txt`.',
      hints: ['Use output redirection with `>`.', 'The command is `docker --version > version.txt`.'],
      validator_id: 'v_version',
    },
  ],
  validators: [
    {
      id: 'v_version',
      filename: 'v_version.sh',
      content:
        '#!/bin/sh\n' +
        CHECK_FN +
        'if [ -s "$F" ]; then\n  check file_exists true "version.txt exists and is not empty"\nelse\n' +
        '  check file_exists false "Create it with: docker --version > version.txt"\nfi\n' +
        'check format true "version.txt starts with Docker version"\n',
      timeout_seconds: 30,
    },
    {
      id: 'v_extra',
      filename: 'v_extra.sh',
      content: '#!/bin/sh\n' + CHECK_FN + 'check daemon true "docker info succeeds, the daemon responds"\n',
      timeout_seconds: 30,
    },
  ],
  reference_solution: '#!/bin/sh\ncd /workspace || exit 1\ndocker --version > version.txt\n',
  resources: { cpus: 1.0, memory_mb: 512, disk_mb: 1024, pids_limit: 256 },
  ttl_minutes: 60,
  allow_egress: false,
  requires_dind: true,
  registry: false,
  read_only_rootfs: true,
  source: 'llm',
  notes: [],
};

describe('normalizeSandbox', () => {
  const lab = normalizeSandbox(S01E03) as Lab;

  it('maps the stored SandboxSpec fields', () => {
    expect(lab).toMatchObject({
      lessonId: 's01e03',
      title: 'Verify your Docker installation',
      environment: 'docker',
      image: 'docker:27-cli',
      requiresDind: true,
      registry: false,
      allowEgress: false,
      ttlMinutes: 60,
      resources: { cpus: 1, memoryMb: 512 },
    });
    expect(lab.starterFiles).toEqual([{ path: 'README.md', content: '# Verify your Docker installation\n', executable: false }]);
    expect(lab.tasks).toHaveLength(1);
    expect(lab.tasks[0]).toMatchObject({ id: 'task_version', title: 'Check the Docker client version' });
    expect(lab.tasks[0].hints).toHaveLength(2);
  });

  it('describes checks from passing messages only and links them to tasks', () => {
    expect(lab.tasks[0].checks).toEqual(['version.txt exists and is not empty', 'version.txt starts with Docker version']);
    expect(lab.otherChecks).toEqual(['docker info succeeds, the daemon responds']);
  });

  it('never exposes the reference solution or validator scripts', () => {
    const json = JSON.stringify(lab);
    expect(json).not.toContain('#!/bin/sh');
    expect(json).not.toContain('cd /workspace || exit 1');
    expect(json).not.toContain('Create it with');
  });

  it('prefers explicit validator descriptions and handles odd input', () => {
    expect(validatorChecks({ id: 'v', description: 'Checks the file exists', content: 'check x true "ignored"' })).toEqual([
      'Checks the file exists',
    ]);
    expect(normalizeSandbox(null)).toBeNull();
    const minimal = normalizeSandbox({ instructions: 'Step one\nStep two' }) as Lab;
    expect(minimal.tasks.map((t) => t.instruction)).toEqual(['Step one', 'Step two']);
    expect(minimal.requiresDind).toBe(false);
  });

  it('sanitises starter file paths', () => {
    expect(safeStarterPath('../../etc/passwd')).toBe('etc/passwd');
    expect(safeStarterPath('/src\\app.py')).toBe('src/app.py');
    expect(normalizeSandbox({ starter_files: [{ path: '..', content: 'x' }] })?.starterFiles).toEqual([]);
  });
});

describe('buildRunCommands', () => {
  const MOUNT = '-v "$PWD":/workspace -w /workspace';

  it('runs plain images as a one-step shell without network when egress is off', () => {
    const plan = buildRunCommands({ lessonId: 's03e01', image: 'alpine/git:2.45.2', requiresDind: false, registry: false, allowEgress: false });
    expect(plan.steps).toEqual([
      { label: 'Start a shell in the lab image', command: `docker run --rm -it --network none ${MOUNT} --entrypoint sh alpine/git:2.45.2` },
    ]);
    expect(plan.cleanup).toEqual([]);
    const online = buildRunCommands({ lessonId: 'x', image: 'ubuntu:24.04', requiresDind: false, registry: false, allowEgress: true });
    expect(online.steps[0].command).toBe(`docker run --rm -it ${MOUNT} --entrypoint sh ubuntu:24.04`);
  });

  it('uses the docker:27-dind + docker:27-cli two-step for requires_dind', () => {
    const plan = buildRunCommands({ lessonId: 's01e03', image: 'docker:27-cli', requiresDind: true, registry: false, allowEgress: false });
    expect(plan.steps.map((s) => s.command)).toEqual([
      'docker run -d --rm --privileged --name ddi-lab-s01e03-dind -e DOCKER_TLS_CERTDIR= docker:27-dind',
      `docker run --rm -it --network container:ddi-lab-s01e03-dind -e DOCKER_HOST=tcp://localhost:2375 ${MOUNT} --entrypoint sh docker:27-cli`,
    ]);
    expect(plan.cleanup.map((s) => s.command)).toEqual(['docker rm -f ddi-lab-s01e03-dind']);
  });

  it('adds a registry:2 sidecar reachable as registry:5000', () => {
    const plan = buildRunCommands({ lessonId: 's04e02', image: 'docker:27-cli', requiresDind: true, registry: true, allowEgress: true });
    const cmds = plan.steps.map((s) => s.command);
    expect(cmds[0]).toBe('docker network create ddi-lab-s04e02-net');
    expect(cmds[1]).toBe('docker run -d --rm --name ddi-lab-s04e02-registry --network ddi-lab-s04e02-net --network-alias registry registry:2');
    expect(cmds[2]).toBe(
      'docker run -d --rm --privileged --name ddi-lab-s04e02-dind --network ddi-lab-s04e02-net -e DOCKER_TLS_CERTDIR= docker:27-dind --insecure-registry=registry:5000',
    );
    expect(cmds[3]).toContain('--network container:ddi-lab-s04e02-dind');
    expect(plan.cleanup[0].command).toBe('docker rm -f ddi-lab-s04e02-dind ddi-lab-s04e02-registry && docker network rm ddi-lab-s04e02-net');
  });

  it('never puts an unsafe image or lesson id into the shell commands', () => {
    const plain = buildRunCommands({ lessonId: 'a;rm -rf', image: 'x; rm -rf /', requiresDind: false, registry: false, allowEgress: true });
    expect(plain.steps[0].command).toBe(`docker run --rm -it ${MOUNT} --entrypoint sh <image>`);
    const dind = buildRunCommands({ lessonId: '$(id)', image: '$(id)', requiresDind: true, registry: false, allowEgress: true });
    for (const s of dind.steps) expect(s.command).not.toContain('$(');
    expect(dind.steps[1].command.endsWith(' docker:27-cli')).toBe(true);
  });
});

describe('normalizeShotlist', () => {
  it('reports recorded commands and failed steps', () => {
    const demo = normalizeShotlist({
      lesson_id: 's02e01',
      shots: [
        { id: 'demo_01', label: 'docker --version', status: 'ok', failed: false },
        { id: 'demo_02', label: 'docker info', status: 'error', failed: true },
      ],
      recorded_commands: ['docker --version', 'docker info'],
      review_required: false,
      generated_at: '2026-10-16T14:42:31+00:00',
    });
    expect(demo).toEqual({
      recorded: true,
      commands: ['docker --version', 'docker info'],
      failedSteps: 1,
      reviewRequired: false,
      generatedAt: '2026-10-16T14:42:31+00:00',
    });
    expect(normalizeShotlist({ shots: [{ label: 'ls' }] })?.commands).toEqual(['ls']);
    expect(normalizeShotlist({})?.recorded).toBe(false);
    expect(normalizeShotlist('nope')).toBeNull();
  });
});

it('builds lab and demo asset paths', () => {
  expect(sandboxPathForLesson('s01e03')).toBe('sandboxes/s01e03.json');
  expect(shotlistPathForLesson('s02e01')).toBe('demos/s02e01/shotlist.json');
});
