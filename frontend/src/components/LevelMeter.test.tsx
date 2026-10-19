import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import LevelMeter from './LevelMeter';

describe('LevelMeter', () => {
  it('exposes the level as an accessible meter', () => {
    render(<LevelMeter percent={42.4} db={-34.6} clipping={false} />);
    const meter = screen.getByRole('meter', { name: 'Microphone input level' });
    expect(meter).toHaveAttribute('aria-valuenow', '42');
    expect(meter).toHaveAttribute('aria-valuemin', '0');
    expect(meter).toHaveAttribute('aria-valuemax', '100');
    expect(meter.getAttribute('aria-valuetext')).toContain('-35 dBFS');
  });

  it('mentions clipping in the value text and clamps out-of-range values', () => {
    render(<LevelMeter percent={150} db={0} clipping />);
    const meter = screen.getByRole('meter');
    expect(meter).toHaveAttribute('aria-valuenow', '100');
    expect(meter.getAttribute('aria-valuetext')).toContain('clipping');
  });
});
