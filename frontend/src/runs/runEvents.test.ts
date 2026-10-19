import { describe, expect, it } from 'vitest';
import {
  MAX_LOGS,
  TERMINAL_STATUSES,
  backoffDelay,
  initialRunState,
  normaliseCost,
  parseServerMessage,
  phaseStatus,
  runReducer,
  type RunSnapshot,
  type RunStatusPayload,
} from './runEvents';

const snap = (over: Partial<RunSnapshot> = {}): RunSnapshot => ({
  id: 'r1',
  program_name: 'CMA',
  mode: 'review',
  phase: 'spec',
  status: 'running',
  error: null,
  awaiting_approval: false,
  cost_usd: 0.5,
  completed_phases: ['understand', 'scope_check'],
  logs: [],
  ...over,
});

const log = (message: string) => ({ level: 'info', message, timestamp: '2026-01-01T00:00:00Z' });

describe('runReducer', () => {
  it('applies snapshots and status messages', () => {
    let s = runReducer(initialRunState, { type: 'snapshot', run: snap() });
    expect(s.run?.phase).toBe('spec');
    s = runReducer(s, { type: 'message', message: { type: 'status', run: snap({ phase: 'execute', cost_usd: 2 }) } });
    expect(s.run?.cost_usd).toBe(2);
    expect(s.ended).toBe(false);
  });

  it('appends log entries and caps the buffer', () => {
    let s = initialRunState;
    for (let i = 0; i < MAX_LOGS + 5; i++) {
      s = runReducer(s, { type: 'message', message: { type: 'log', entry: log(`m${i}`) } });
    }
    expect(s.logs).toHaveLength(MAX_LOGS);
    expect(s.logs[s.logs.length - 1].message).toBe(`m${MAX_LOGS + 4}`);
  });

  it('keeps longer local logs when a snapshot has fewer', () => {
    let s = runReducer(initialRunState, { type: 'message', message: { type: 'log', entry: log('a') } });
    s = runReducer(s, { type: 'snapshot', run: snap({ logs: [] }) });
    expect(s.logs).toHaveLength(1);
  });

  it('end message marks the run ended and pins connection closed', () => {
    let s = runReducer(initialRunState, { type: 'snapshot', run: snap({ awaiting_approval: true }) });
    s = runReducer(s, { type: 'message', message: { type: 'end', status: 'failed', error: 'boom' } });
    expect(s.ended).toBe(true);
    expect(s.run?.status).toBe('failed');
    expect(s.run?.awaiting_approval).toBe(false);
    expect(s.error).toBe('boom');
    expect(runReducer(s, { type: 'connection', state: 'reconnecting' }).connection).toBe('closed');
  });

  it('terminal snapshot status ends the run', () => {
    expect(runReducer(initialRunState, { type: 'snapshot', run: snap({ status: 'completed' }) }).ended).toBe(true);
  });

  it('keeps completed_phases and logs when a status message lacks them', () => {
    const entries = [log('a'), log('b')];
    let s = runReducer(initialRunState, { type: 'snapshot', run: snap({ logs: entries }) });
    // Shape of a WS run_summary: no logs, no completed_phases.
    const summary: RunStatusPayload = {
      id: 'r1',
      program_name: 'CMA',
      mode: 'review',
      phase: 'execute',
      status: 'running',
      error: null,
      awaiting_approval: false,
      cost_usd: 1,
    };
    s = runReducer(s, { type: 'message', message: { type: 'status', run: summary } });
    expect(s.run?.phase).toBe('execute');
    expect(s.run?.completed_phases).toEqual(['understand', 'scope_check']);
    expect(s.run?.logs).toEqual(entries);
    expect(s.logs).toEqual(entries);
    expect(phaseStatus(s.run, 'understand')).toBe('done');

    // When the message does carry completed_phases, it wins.
    s = runReducer(s, {
      type: 'message',
      message: { type: 'status', run: { ...summary, completed_phases: ['understand', 'scope_check', 'spec'] } },
    });
    expect(s.run?.completed_phases).toEqual(['understand', 'scope_check', 'spec']);
  });
});

describe('TERMINAL_STATUSES', () => {
  it('matches the backend run statuses exactly', () => {
    expect([...TERMINAL_STATUSES].sort()).toEqual(['cancelled', 'completed', 'failed']);
  });

  it('ends on completed/failed/cancelled only', () => {
    for (const status of ['completed', 'failed', 'cancelled']) {
      expect(runReducer(initialRunState, { type: 'snapshot', run: snap({ status }) }).ended).toBe(true);
    }
    for (const status of ['queued', 'running', 'paused', 'succeeded', 'error']) {
      expect(runReducer(initialRunState, { type: 'snapshot', run: snap({ status }) }).ended).toBe(false);
    }
  });

  it('records server error messages', () => {
    const s = runReducer(initialRunState, { type: 'message', message: { type: 'error', detail: 'forbidden' } });
    expect(s.error).toBe('forbidden');
  });
});

describe('parseServerMessage', () => {
  it('accepts known types and rejects junk', () => {
    expect(parseServerMessage('{"type":"log","entry":{"level":"info","message":"x","timestamp":"t"}}')?.type).toBe('log');
    expect(parseServerMessage('not json')).toBeNull();
    expect(parseServerMessage('{"type":"other"}')).toBeNull();
    expect(parseServerMessage('null')).toBeNull();
    expect(parseServerMessage('{"type":"status"}')).toBeNull();
  });

  it('normalises a decimal-string cost_usd in status messages to a number', () => {
    const msg = parseServerMessage(
      JSON.stringify({ type: 'status', run: { id: 'r1', status: 'running', phase: 'spec', cost_usd: '1.2500' } }),
    );
    expect(msg?.type).toBe('status');
    if (msg?.type !== 'status') throw new Error('expected status');
    expect(msg.run.cost_usd).toBe(1.25);
    expect(typeof msg.run.cost_usd).toBe('number');

    const bad = parseServerMessage(JSON.stringify({ type: 'status', run: { id: 'r1', status: 'running', cost_usd: 'abc' } }));
    expect(bad?.type === 'status' && bad.run.cost_usd).toBe(0);
  });
});

describe('normaliseCost', () => {
  it('handles strings, numbers and missing values', () => {
    expect(normaliseCost('0.5000')).toBe(0.5);
    expect(normaliseCost(2)).toBe(2);
    expect(normaliseCost(null)).toBe(0);
    expect(normaliseCost(undefined)).toBe(0);
    expect(normaliseCost('NaN')).toBe(0);
  });
});

describe('phaseStatus', () => {
  it('derives done / current / pending / failed', () => {
    const run = snap();
    expect(phaseStatus(run, 'understand')).toBe('done');
    expect(phaseStatus(run, 'spec')).toBe('current');
    expect(phaseStatus(run, 'deliver')).toBe('pending');
    expect(phaseStatus(snap({ status: 'failed' }), 'spec')).toBe('failed');
    expect(phaseStatus(null, 'spec')).toBe('pending');
  });
});

describe('backoffDelay', () => {
  it('doubles from the base and caps at max', () => {
    expect([0, 1, 2, 3].map((a) => backoffDelay(a))).toEqual([1000, 2000, 4000, 8000]);
    expect(backoffDelay(50)).toBe(30000);
    expect(backoffDelay(-3)).toBe(1000);
  });

  it('is monotonic non-decreasing and bounded', () => {
    for (let a = 0; a < 40; a++) {
      expect(backoffDelay(a + 1)).toBeGreaterThanOrEqual(backoffDelay(a));
      expect(backoffDelay(a)).toBeLessThanOrEqual(30000);
    }
  });
});
