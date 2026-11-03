import { render } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { brandColor, PLACEHOLDER_FILL_KEY } from './brandTokens';
import MenuIcon, { glyphColorKeyFor, MenuIconTile } from './MenuIcon';
import { MENU_ICONS, NAV_ITEM_IDS } from './registry';

afterEach(() => vi.restoreAllMocks());

describe('MenuIcon', () => {
  it.each(NAV_ITEM_IDS)('renders %s as a decorative 28 px tile with a 16 px, 2 px-stroke glyph', (id) => {
    const { container } = render(<MenuIcon id={id} />);
    const tile = container.querySelector(`svg[data-menu-icon="${id}"]`)!;
    expect(tile).not.toBeNull();
    expect(tile.getAttribute('aria-hidden')).toBe('true');
    expect(tile.getAttribute('focusable')).toBe('false');
    expect(tile.getAttribute('width')).toBe('28');
    expect(tile.querySelector('rect')!.getAttribute('rx')).toBe('8');

    const glyphBox = tile.querySelector('svg')!;
    expect(glyphBox.getAttribute('width')).toBe('16');
    expect(glyphBox.getAttribute('viewBox')).toBe('0 0 24 24');
    const g = glyphBox.querySelector('g')!;
    // 3 units on a 24-unit grid drawn at 16 px = 2 px.
    expect(g.getAttribute('stroke-width')).toBe('3');
    expect(g.getAttribute('stroke')).toBe(brandColor(glyphColorKeyFor(MENU_ICONS[id].fill)));

    const gradientId = /^url\(#(.+)\)$/.exec(tile.querySelector('rect')!.getAttribute('fill') ?? '')?.[1];
    expect(gradientId).toBeTruthy();
    const gradient = tile.querySelector(`[id="${gradientId}"]`)!;
    const stops = [...gradient.querySelectorAll('stop')].map((s) => s.getAttribute('stop-color'));
    expect(stops).toEqual(MENU_ICONS[id].fill.map(brandColor));
  });

  it('gives each tile its own gradient id', () => {
    const { container } = render(
      <>
        <MenuIcon id="runs" />
        <MenuIcon id="consent" />
      </>,
    );
    const fills = [...container.querySelectorAll('svg[data-menu-icon] > rect')].map((r) => r.getAttribute('fill'));
    expect(fills).toHaveLength(2);
    expect(new Set(fills).size).toBe(2);
  });

  it('shows the neutral placeholder tile for an unknown id', () => {
    const { container } = render(<MenuIcon id="not-a-nav-item" />);
    const tile = container.querySelector('svg[data-menu-icon-placeholder]')!;
    expect(tile.getAttribute('aria-hidden')).toBe('true');
    expect(tile.getAttribute('width')).toBe('28');
    expect(tile.querySelector('rect')!.getAttribute('fill')).toBe(brandColor(PLACEHOLDER_FILL_KEY));
  });

  it('falls back to the placeholder tile when the glyph throws', () => {
    vi.spyOn(console, 'error').mockImplementation(() => {});
    vi.spyOn(console, 'warn').mockImplementation(() => {});
    const Broken = (): never => {
      throw new Error('broken glyph');
    };
    const { container } = render(
      <MenuIconTile id="runs" spec={{ glyph: Broken, fill: ['colors.accent'] }} />,
    );
    expect(container.querySelector('svg[data-menu-icon-placeholder]')).not.toBeNull();
    expect(container.querySelector('svg[data-menu-icon]')).toBeNull();
  });
});
