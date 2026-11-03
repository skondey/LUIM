import { Component, useId, type ErrorInfo, type ReactNode } from 'react';
import { brandColor, GLYPH_COLOR_KEYS, PLACEHOLDER_FILL_KEY, type BrandColorKey } from './brandTokens';
import { hexToRgb, pickBestContrast } from './contrast';
import { isNavItemId, MENU_ICONS, type MenuIconSpec } from './registry';

/** One icon style for the whole Sidebar (Req 14.3). */
export const TILE_SIZE = 28;
export const TILE_RADIUS = 8;
export const GLYPH_SIZE = 16;
export const GLYPH_STROKE = 2;

/** Glyphs are drawn on a 24-unit grid and scaled to GLYPH_SIZE; this keeps the rendered stroke at GLYPH_STROKE px. */
const GLYPH_GRID = 24;
const GLYPH_STROKE_UNITS = (GLYPH_STROKE * GLYPH_GRID) / GLYPH_SIZE;
const GLYPH_OFFSET = (TILE_SIZE - GLYPH_SIZE) / 2;

/** Brand_Kit key of the glyph colour with the best worst-case contrast across the tile gradient (Req 14.4). */
export function glyphColorKeyFor(fill: readonly BrandColorKey[]): BrandColorKey {
  const stops = fill.map((k) => hexToRgb(brandColor(k)));
  const candidates = GLYPH_COLOR_KEYS.map((k) => hexToRgb(brandColor(k)));
  return GLYPH_COLOR_KEYS[pickBestContrast(candidates, stops)];
}

interface TileProps {
  className?: string;
}

/** Neutral tile of the same size, shown when a Menu_Icon cannot render (Req 14.11). */
export function PlaceholderTile({ className }: TileProps) {
  return (
    <svg
      width={TILE_SIZE}
      height={TILE_SIZE}
      viewBox={`0 0 ${TILE_SIZE} ${TILE_SIZE}`}
      aria-hidden="true"
      focusable="false"
      className={className}
      data-menu-icon-placeholder=""
    >
      <rect width={TILE_SIZE} height={TILE_SIZE} rx={TILE_RADIUS} fill={brandColor(PLACEHOLDER_FILL_KEY)} />
    </svg>
  );
}

function Tile({ id, spec, className }: TileProps & { id: string; spec: MenuIconSpec }) {
  const gradientId = `menu-icon-${useId().replace(/[^a-zA-Z0-9_-]/g, '')}`;
  const stops = spec.fill.map(brandColor);
  const glyphColor = brandColor(glyphColorKeyFor(spec.fill));
  const Glyph = spec.glyph;
  return (
    <svg
      width={TILE_SIZE}
      height={TILE_SIZE}
      viewBox={`0 0 ${TILE_SIZE} ${TILE_SIZE}`}
      aria-hidden="true"
      focusable="false"
      className={className}
      data-menu-icon={id}
    >
      <defs>
        <linearGradient id={gradientId} x1="0" y1="0" x2="1" y2="1">
          {stops.map((color, i) => (
            <stop key={i} offset={stops.length === 1 ? 0 : i / (stops.length - 1)} stopColor={color} />
          ))}
        </linearGradient>
      </defs>
      <rect width={TILE_SIZE} height={TILE_SIZE} rx={TILE_RADIUS} fill={`url(#${gradientId})`} />
      <svg
        x={GLYPH_OFFSET}
        y={GLYPH_OFFSET}
        width={GLYPH_SIZE}
        height={GLYPH_SIZE}
        viewBox={`0 0 ${GLYPH_GRID} ${GLYPH_GRID}`}
        overflow="visible"
      >
        <g
          fill="none"
          stroke={glyphColor}
          strokeWidth={GLYPH_STROKE_UNITS}
          strokeLinecap="round"
          strokeLinejoin="round"
        >
          <Glyph />
        </g>
      </svg>
    </svg>
  );
}

class MenuIconBoundary extends Component<{ className?: string; children: ReactNode }, { failed: boolean }> {
  state = { failed: false };

  static getDerivedStateFromError() {
    return { failed: true };
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    if (import.meta.env.DEV) console.warn('Menu_Icon failed to render; showing placeholder', error, info.componentStack);
  }

  render() {
    return this.state.failed ? <PlaceholderTile className={this.props.className} /> : this.props.children;
  }
}

/** Renders `spec` as a tile; any render error falls back to the placeholder tile. */
export function MenuIconTile({ id, spec, className }: { id: string; spec: MenuIconSpec } & TileProps) {
  return (
    <MenuIconBoundary className={className}>
      <Tile id={id} spec={spec} className={className} />
    </MenuIconBoundary>
  );
}

/**
 * Decorative 28 px Sidebar tile for a navigation item. Hidden from assistive tech, so the
 * item's text label (or `aria-label` when collapsed) is the only thing announced (Req 14.5).
 * Unknown ids render the placeholder tile.
 */
export default function MenuIcon({ id, className }: { id: string } & TileProps) {
  if (!isNavItemId(id)) return <PlaceholderTile className={className} />;
  return <MenuIconTile id={id} spec={MENU_ICONS[id]} className={className} />;
}
